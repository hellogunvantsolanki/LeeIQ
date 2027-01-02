import asyncio
import atexit
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx

from sandbox.config import (
    ONLINECOMPILER_PISTON_URL,
    _MAX_429_RETRIES,
    _MAX_REMOTE_CONCURRENCY,
    _NON_RETRYABLE_HTTP_STATUSES,
    _SANDBOX_BUSY_MESSAGE,
    _SANDBOX_TOTAL_BUDGET_SEC,
    _SEMAPHORE_WAIT_TIMEOUT,
    _TRANSIENT_BACKOFF_SECONDS,
    _TRANSIENT_EXCEPTIONS,
    _TRANSIENT_HTTP_STATUSES,
    _get_max_remote_concurrency,
    _get_run_tests_url,
    _get_sandbox_checker,
    _get_sandbox_per_test_timeout_sec,
    _get_sandbox_total_budget_sec,
    _get_semaphore_wait_timeout,
    capture_service_exception,
)

logger = logging.getLogger(__name__)

# Sync concurrency gate & persistent client (kept for /run custom STDIN trace console)
_REMOTE_SEMAPHORE = threading.BoundedSemaphore(_MAX_REMOTE_CONCURRENCY)

_SANDBOX_HTTP = httpx.Client(
    timeout=httpx.Timeout(connect=3.0, read=6.0, write=3.0, pool=5.0),
    limits=httpx.Limits(
        max_connections=max(16, _MAX_REMOTE_CONCURRENCY * 4),
        max_keepalive_connections=max(8, _MAX_REMOTE_CONCURRENCY * 2),
        keepalive_expiry=30.0,
    ),
)
atexit.register(_SANDBOX_HTTP.close)

# Async persistent pooled client & semaphore keyed by running event loop
# (In production Uvicorn there is 1 event loop for the process lifetime = 1 persistent client.)
_ASYNC_CLIENT_BY_LOOP: Dict[int, Tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}
_ASYNC_SEM_BY_LOOP: Dict[int, Tuple[asyncio.AbstractEventLoop, int, asyncio.Semaphore]] = {}


def _get_async_sandbox_client() -> httpx.AsyncClient:
    """Returns a persistent pooled httpx.AsyncClient bound to the current event loop."""
    loop = asyncio.get_running_loop()
    loop_key = id(loop)
    entry = _ASYNC_CLIENT_BY_LOOP.get(loop_key)
    if entry is not None:
        cached_loop, cached_client = entry
        if cached_loop is loop and not cached_client.is_closed:
            return cached_client

    # Prune references to closed event loops (e.g., repeated asyncio.run() calls in tests)
    for k in [k for k, (lp, _) in _ASYNC_CLIENT_BY_LOOP.items() if lp.is_closed()]:
        _ASYNC_CLIENT_BY_LOOP.pop(k, None)

    max_conc = _get_max_remote_concurrency()
    budget = _get_sandbox_total_budget_sec()
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=3.0, read=budget, write=3.0, pool=min(5.0, budget)),
        limits=httpx.Limits(
            max_connections=max(16, max_conc * 4),
            max_keepalive_connections=max(8, max_conc * 2),
            keepalive_expiry=30.0,
        ),
    )
    _ASYNC_CLIENT_BY_LOOP[loop_key] = (loop, client)
    return client


def _get_async_remote_semaphore() -> asyncio.Semaphore:
    """Returns an asyncio.Semaphore(MAX_REMOTE_CONCURRENCY) bound to the current event loop."""
    loop = asyncio.get_running_loop()
    loop_key = id(loop)
    max_conc = _get_max_remote_concurrency()
    entry = _ASYNC_SEM_BY_LOOP.get(loop_key)
    if entry is not None:
        cached_loop, cached_limit, cached_sem = entry
        if cached_loop is loop and cached_limit == max_conc:
            return cached_sem

    for k in [k for k, (lp, _, _) in _ASYNC_SEM_BY_LOOP.items() if lp.is_closed()]:
        _ASYNC_SEM_BY_LOOP.pop(k, None)

    sem = asyncio.Semaphore(max_conc)
    _ASYNC_SEM_BY_LOOP[loop_key] = (loop, max_conc, sem)
    return sem


async def close_async_sandbox_client() -> None:
    """Gracefully closes the pooled httpx.AsyncClient for the current event loop."""
    loop = asyncio.get_running_loop()
    entry = _ASYNC_CLIENT_BY_LOOP.pop(id(loop), None)
    if entry is not None:
        _, client = entry
        if not client.is_closed:
            await client.aclose()


def _sandbox_busy_result(
    status_code: int = 503,
    retry_after: int = 3,
    message: str = _SANDBOX_BUSY_MESSAGE,
) -> Dict[str, Any]:
    return {
        "error": True,
        "transient": True,
        "status_code": status_code,
        "retry_after": retry_after,
        "message": message,
    }


def _compute_retry_delay(attempt: int, resp: Optional[httpx.Response] = None) -> float:
    """Computes retry delay: 429 Retry-After clamped to [1s, 5s], else 1s then 2s."""
    if resp is not None and resp.status_code == 429:
        retry_after_hdr = resp.headers.get("Retry-After")
        if retry_after_hdr:
            try:
                return min(5.0, max(1.0, float(str(retry_after_hdr).strip())))
            except ValueError:
                pass
    return _TRANSIENT_BACKOFF_SECONDS[min(attempt, len(_TRANSIENT_BACKOFF_SECONDS) - 1)]


def _execute_remote_piston(
    code_to_run: str,
    stdin_data: str,
    lang_config: Dict[str, str],
    timeout_ms: int = 3500,
) -> Dict[str, Any]:
    """
    Executes code inside an isolated OnlineCompiler.io / Piston remote container
    using pooled keep-alive connections + _REMOTE_SEMAPHORE burst queueing.
    Used by /run (custom STDIN trace console) and legacy sync fallback.
    """
    start = time.monotonic()

    api_key = (
        os.getenv("ONLINECOMPILER_API_KEY", "").strip()
        or os.getenv("PISTON_API_KEY", "").strip()
    )
    custom_url = os.getenv("PISTON_API_URL", "").strip()

    if custom_url:
        target_url = custom_url
    elif api_key:
        target_url = ONLINECOMPILER_PISTON_URL
    else:
        return {
            "error": True,
            "status_code": 0,
            "message": "Remote sandbox is not configured on the server.",
        }

    payload = {
        "language": lang_config["language"],
        "version": lang_config["version"],
        "files": [
            {
                "name": lang_config.get("filename", f"solution.{lang_config['ext']}"),
                "content": code_to_run,
            }
        ],
        "stdin": stdin_data,
        "run_timeout": timeout_ms,
        "compile_timeout": 5000,
    }

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Lee_IQ-Arcade-Judge/2.6",
    }
    if api_key:
        headers["Authorization"] = api_key

    remaining = _SANDBOX_TOTAL_BUDGET_SEC - (time.monotonic() - start)
    if remaining <= 0:
        return _sandbox_busy_result()

    acquire_timeout = min(_SEMAPHORE_WAIT_TIMEOUT, remaining)
    acquired = _REMOTE_SEMAPHORE.acquire(timeout=acquire_timeout)
    if not acquired:
        return _sandbox_busy_result()

    try:
        for attempt in range(_MAX_429_RETRIES + 1):
            if attempt > 0 and (time.monotonic() - start) > _SANDBOX_TOTAL_BUDGET_SEC:
                logger.warning(
                    "Remote sandbox exceeded %.1fs total budget before retry %d",
                    _SANDBOX_TOTAL_BUDGET_SEC,
                    attempt,
                )
                return _sandbox_busy_result()

            resp: Optional[httpx.Response] = None
            transient_exc: Optional[BaseException] = None
            try:
                resp = _SANDBOX_HTTP.post(target_url, json=payload, headers=headers)
            except _TRANSIENT_EXCEPTIONS as exc:
                transient_exc = exc
            except Exception as exc:
                logger.warning("Remote sandbox request failed: %s", exc)
                capture_service_exception(
                    exc,
                    service="online_compiler",
                    language=lang_config.get("canonical"),
                )
                return {
                    "error": True,
                    "transient": False,
                    "status_code": 0,
                    "message": "Remote sandbox is temporarily unreachable. Please try again shortly.",
                }

            if resp is not None and 200 <= resp.status_code < 300:
                return resp.json()

            is_transient_http = (
                resp is not None
                and resp.status_code in _TRANSIENT_HTTP_STATUSES
                and resp.status_code not in _NON_RETRYABLE_HTTP_STATUSES
            )
            if transient_exc is None and not is_transient_http:
                assert resp is not None
                logger.warning("Remote sandbox non-retryable HTTP %s: %s", resp.status_code, (resp.text or "")[:200])
                capture_service_exception(
                    RuntimeError(f"OnlineCompiler HTTP {resp.status_code}"),
                    service="online_compiler",
                    status_code=resp.status_code,
                    language=lang_config.get("canonical"),
                )
                return {
                    "error": True,
                    "transient": False,
                    "status_code": resp.status_code,
                    "message": "Remote sandbox is temporarily unavailable. Please try again shortly.",
                }

            delay_sec = _compute_retry_delay(attempt, resp)
            retry_after_val = int(round(delay_sec)) if (resp is not None and resp.status_code == 429) else 3
            status_code_val = resp.status_code if resp is not None else 503
            err_label = type(transient_exc).__name__ if transient_exc is not None else f"HTTP {status_code_val}"

            if attempt < _MAX_429_RETRIES:
                elapsed = time.monotonic() - start
                if elapsed > _SANDBOX_TOTAL_BUDGET_SEC or (elapsed + delay_sec) > _SANDBOX_TOTAL_BUDGET_SEC:
                    logger.warning(
                        "Remote sandbox %s exceeded %.1fs budget; aborting retries",
                        err_label,
                        _SANDBOX_TOTAL_BUDGET_SEC,
                    )
                    return _sandbox_busy_result(status_code=status_code_val, retry_after=retry_after_val)

                logger.warning(
                    "Remote sandbox transient %s (attempt %d/%d); retrying in %.1fs",
                    err_label,
                    attempt + 1,
                    _MAX_429_RETRIES + 1,
                    delay_sec,
                )
                time.sleep(delay_sec)
                continue

            exc_to_report: BaseException = (
                transient_exc if transient_exc is not None else RuntimeError(f"OnlineCompiler HTTP {status_code_val}")
            )
            logger.warning("Remote sandbox %s exhausted retries", err_label)
            capture_service_exception(
                exc_to_report,
                service="online_compiler",
                status_code=status_code_val if resp is not None else None,
                language=lang_config.get("canonical"),
            )
            return _sandbox_busy_result(status_code=status_code_val, retry_after=retry_after_val)
    finally:
        _REMOTE_SEMAPHORE.release()

    return _sandbox_busy_result()


async def _execute_remote_run_tests(
    code_to_run: str,
    test_cases: List[Dict[str, Any]],
    lang_config: Dict[str, str],
    per_test_timeout_sec: Optional[float] = None,
    checker: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes ALL visible + hidden test cases in ONE HTTP POST to OnlineCompiler.io's
    /api/run-tests/ endpoint using a persistent pooled httpx.AsyncClient guarded by
    asyncio.Semaphore(MAX_REMOTE_CONCURRENCY) (1 submission = 1 lane).
    """
    start = time.monotonic()
    total_budget = _get_sandbox_total_budget_sec()
    queue_timeout = _get_semaphore_wait_timeout()
    eff_per_test_timeout = (
        float(per_test_timeout_sec)
        if per_test_timeout_sec is not None
        else _get_sandbox_per_test_timeout_sec()
    )
    eff_checker = (checker or _get_sandbox_checker()).strip().lower() or "tokens"
    target_url = _get_run_tests_url()
    canonical_lang = lang_config.get("canonical", lang_config.get("language", "unknown"))
    compiler_id = lang_config.get("compiler")

    api_key = os.getenv("ONLINECOMPILER_API_KEY", "").strip()
    if not api_key and not os.getenv("ONLINECOMPILER_RUN_TESTS_URL", "").strip():
        return {
            "error": True,
            "transient": False,
            "status_code": 0,
            "message": "Remote sandbox is not configured on the server.",
        }
    if not compiler_id:
        return {
            "error": True,
            "transient": False,
            "status_code": 0,
            "message": f"Unsupported remote compiler for '{canonical_lang}'.",
        }

    # Test 0 is the visible sample exposed to users; tests 1..N-1 are strictly hidden.
    tests_payload = [
        {
            "input": str(tc.get("input", "")),
            "expected_output": str(tc.get("expected_output", "")),
            "hidden": idx > 0,
        }
        for idx, tc in enumerate(test_cases)
    ]
    payload: Dict[str, Any] = {
        "compiler": compiler_id,
        "code": code_to_run,
        "checker": eff_checker,
        "time_limit": eff_per_test_timeout,
        "tests": tests_payload,
    }

    # Single Idempotency-Key reused across transient retries so quota is never double-counted.
    idem_key = idempotency_key or str(uuid.uuid4())
    headers: Dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Lee_IQ-Arcade-Judge/3.0",
        "Idempotency-Key": idem_key,
    }
    if api_key:
        headers["Authorization"] = api_key

    remaining = total_budget - (time.monotonic() - start)
    if remaining <= 0:
        return _sandbox_busy_result()

    sem = _get_async_remote_semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=min(queue_timeout, remaining))
    except asyncio.TimeoutError:
        logger.warning(
            "[RUN_TESTS] queue_timeout lang=%s tests=%d budget=%.1fs",
            canonical_lang,
            len(tests_payload),
            total_budget,
        )
        return _sandbox_busy_result()

    try:
        client = _get_async_sandbox_client()
        for attempt in range(_MAX_429_RETRIES + 1):
            remaining = total_budget - (time.monotonic() - start)
            if remaining <= 0:
                logger.warning(
                    "[RUN_TESTS] budget_exhausted lang=%s tests=%d attempt=%d",
                    canonical_lang,
                    len(tests_payload),
                    attempt + 1,
                )
                return _sandbox_busy_result()

            req_timeout = httpx.Timeout(
                connect=min(3.0, remaining),
                read=remaining,
                write=min(3.0, remaining),
                pool=min(5.0, remaining),
            )
            resp: Optional[httpx.Response] = None
            transient_exc: Optional[BaseException] = None
            try:
                resp = await client.post(
                    target_url,
                    json=payload,
                    headers=headers,
                    timeout=req_timeout,
                )
            except _TRANSIENT_EXCEPTIONS as exc:
                transient_exc = exc
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - start) * 1000)
                logger.warning(
                    "[RUN_TESTS] error lang=%s tests=%d ms=%d err=%s",
                    canonical_lang,
                    len(tests_payload),
                    elapsed_ms,
                    type(exc).__name__,
                )
                capture_service_exception(exc, service="online_compiler_run_tests", language=canonical_lang)
                return {
                    "error": True,
                    "transient": False,
                    "status_code": 0,
                    "message": "Remote sandbox is temporarily unreachable. Please try again shortly.",
                }

            elapsed_ms = int((time.monotonic() - start) * 1000)
            if resp is not None and 200 <= resp.status_code < 300:
                data = resp.json()
                sub_id = str(data.get("submission") or idem_key[:12])
                logger.info(
                    "[RUN_TESTS] sub=%s lang=%s tests=%d http=%d verdict=%s ms=%d",
                    sub_id,
                    canonical_lang,
                    len(tests_payload),
                    resp.status_code,
                    data.get("verdict"),
                    elapsed_ms,
                )
                return data

            is_transient_http = (
                resp is not None
                and resp.status_code in _TRANSIENT_HTTP_STATUSES
                and resp.status_code not in _NON_RETRYABLE_HTTP_STATUSES
            )
            if transient_exc is None and not is_transient_http:
                assert resp is not None
                logger.warning(
                    "[RUN_TESTS] sub=%s lang=%s tests=%d http=%d non_retryable ms=%d",
                    idem_key[:12],
                    canonical_lang,
                    len(tests_payload),
                    resp.status_code,
                    elapsed_ms,
                )
                capture_service_exception(
                    RuntimeError(f"OnlineCompiler run-tests HTTP {resp.status_code}"),
                    service="online_compiler_run_tests",
                    status_code=resp.status_code,
                    language=canonical_lang,
                )
                return {
                    "error": True,
                    "transient": False,
                    "status_code": resp.status_code,
                    "message": "Remote sandbox is temporarily unavailable. Please try again shortly.",
                }

            delay_sec = _compute_retry_delay(attempt, resp)
            retry_after_val = int(round(delay_sec)) if (resp is not None and resp.status_code == 429) else 3
            status_code_val = resp.status_code if resp is not None else 503
            err_label = type(transient_exc).__name__ if transient_exc is not None else f"HTTP {status_code_val}"

            if attempt < _MAX_429_RETRIES:
                elapsed = time.monotonic() - start
                if elapsed >= total_budget or (elapsed + delay_sec) > total_budget:
                    logger.warning(
                        "[RUN_TESTS] sub=%s lang=%s tests=%d %s budget_abort ms=%d",
                        idem_key[:12],
                        canonical_lang,
                        len(tests_payload),
                        err_label,
                        elapsed_ms,
                    )
                    return _sandbox_busy_result(status_code=status_code_val, retry_after=retry_after_val)

                logger.warning(
                    "[RUN_TESTS] sub=%s lang=%s tests=%d %s retry=%d/%d delay=%.1fs",
                    idem_key[:12],
                    canonical_lang,
                    len(tests_payload),
                    err_label,
                    attempt + 1,
                    _MAX_429_RETRIES,
                    delay_sec,
                )
                await asyncio.sleep(delay_sec)
                continue

            exc_to_report: BaseException = (
                transient_exc if transient_exc is not None else RuntimeError(f"OnlineCompiler run-tests HTTP {status_code_val}")
            )
            logger.warning(
                "[RUN_TESTS] sub=%s lang=%s tests=%d %s retries_exhausted ms=%d",
                idem_key[:12],
                canonical_lang,
                len(tests_payload),
                err_label,
                elapsed_ms,
            )
            capture_service_exception(
                exc_to_report,
                service="online_compiler_run_tests",
                status_code=status_code_val if resp is not None else None,
                language=canonical_lang,
            )
            return _sandbox_busy_result(status_code=status_code_val, retry_after=retry_after_val)
    finally:
        sem.release()

    return _sandbox_busy_result()
