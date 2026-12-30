import atexit
import logging
import os
import threading
import time
from typing import Any, Dict, Optional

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
    capture_service_exception,
)

logger = logging.getLogger(__name__)

_REMOTE_SEMAPHORE = threading.BoundedSemaphore(_MAX_REMOTE_CONCURRENCY)

# Persistent HTTP keep-alive connection pool
_SANDBOX_HTTP = httpx.Client(
    timeout=httpx.Timeout(connect=3.0, read=6.0, write=3.0, pool=5.0),
    limits=httpx.Limits(
        max_connections=max(16, _MAX_REMOTE_CONCURRENCY * 4),
        max_keepalive_connections=max(8, _MAX_REMOTE_CONCURRENCY * 2),
        keepalive_expiry=30.0,
    ),
)
atexit.register(_SANDBOX_HTTP.close)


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
    Logs upstream details server-side only (Bug #5).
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
