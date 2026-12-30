import asyncio
import sys
import threading
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
import routers.execution  # noqa: E402
import runner  # noqa: E402
import sandbox.judge  # noqa: E402

client = TestClient(main.app, raise_server_exceptions=False)


def _fake_response(status_code: int, json_body=None, headers=None, text: str = "") -> httpx.Response:
    req = httpx.Request("POST", runner.ONLINECOMPILER_PISTON_URL)
    if json_body is not None:
        return httpx.Response(status_code, json=json_body, headers=headers or {}, request=req)
    return httpx.Response(status_code, text=text, headers=headers or {}, request=req)


def test_sandbox_retries_429_retry_after_and_503_then_succeeds(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)

    sleep_calls = []
    monkeypatch.setattr(runner.time, "sleep", lambda sec: sleep_calls.append(sec))

    responses = iter([
        _fake_response(429, headers={"Retry-After": "4"}, text="rate limited"),
        _fake_response(503, text="upstream busy"),
        _fake_response(200, json_body={"run": {"stdout": "42\n", "stderr": "", "code": 0, "wall_time": 12}}),
    ])
    post_calls = []

    def fake_post(url, json=None, headers=None):
        post_calls.append(url)
        return next(responses)

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_post)

    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    res = client.post(
        "/run-code",
        json={"user_code": "print(42)", "stdin": "", "language": "python"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["stdout"].strip() == "42"
    assert len(post_calls) == 3
    assert sleep_calls == [4.0, 2.0]

    # Verify Retry-After bounds clamping (min 1s, max 5s) and short 1s/2s backoff
    assert runner._compute_retry_delay(0, _fake_response(429, headers={"Retry-After": "0.1"})) == 1.0
    assert runner._compute_retry_delay(0, _fake_response(429, headers={"Retry-After": "25"})) == 5.0
    assert runner._compute_retry_delay(0, _fake_response(503)) == 1.0
    assert runner._compute_retry_delay(1, _fake_response(503)) == 2.0


def test_sandbox_persistent_503_and_timeout_return_clean_503_json(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)

    sleep_calls = []
    monkeypatch.setattr(runner.time, "sleep", lambda sec: sleep_calls.append(sec))

    post_calls = []

    def always_503(url, json=None, headers=None):
        post_calls.append(url)
        return _fake_response(503, text="service unavailable")

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", always_503)

    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    resp = client.post(
        "/run-code",
        json={"user_code": "print(1)", "stdin": "", "language": "python"},
    )
    assert resp.status_code == 503
    assert resp.json() == {
        "error": "sandbox_busy",
        "message": "Sandbox is temporarily busy — click Run again in a few seconds.",
        "retry_after": 3,
    }
    assert resp.headers.get("retry-after") == "3"
    assert len(post_calls) == 3
    assert sleep_calls == [1.0, 2.0]

    # Network timeouts also retry up to 2 times (3 tries total) and degrade to 503 JSON
    sleep_calls.clear()
    post_calls.clear()

    def always_timeout(url, json=None, headers=None):
        post_calls.append(url)
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", always_timeout)
    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    timeout_resp = client.post(
        "/run-code",
        json={"user_code": "print(1)", "stdin": "", "language": "python"},
    )
    assert timeout_resp.status_code == 503
    assert timeout_resp.json()["error"] == "sandbox_busy"
    assert len(post_calls) == 3
    assert sleep_calls == [1.0, 2.0]


def test_sandbox_never_retries_non_transient_4xx(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)

    sleep_calls = []
    monkeypatch.setattr(runner.time, "sleep", lambda sec: sleep_calls.append(sec))

    for status in (400, 401, 403, 413, 422):
        post_calls = []

        def fake_non_retryable(url, json=None, headers=None, _status=status):
            post_calls.append(url)
            return _fake_response(_status, text="bad request")

        monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_non_retryable)

        with main._RUN_RATE_LOCK:
            main._RUN_RATE_BUCKETS.clear()

        resp = client.post(
            "/run-code",
            json={"user_code": "print(1)", "stdin": "", "language": "python"},
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert resp.json()["error_type"] == "sandbox"
        assert len(post_calls) == 1, f"HTTP {status} must not be retried"
        assert sleep_calls == []


def test_api_run_does_not_block_event_loop_for_health(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow_run_custom_code(user_code: str, stdin_data: str = "", language: str = "python"):
        started.set()
        release.wait(timeout=5.0)
        return {
            "ok": True,
            "error_type": None,
            "stdout": "ok\n",
            "stderr": "",
            "runtime_ms": 5,
            "exit_code": 0,
            "execution_mode": "remote",
        }

    monkeypatch.setattr(routers.execution, "run_custom_code", slow_run_custom_code)
    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    async def _run_concurrently():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            run_task = asyncio.create_task(
                ac.post(
                    "/api/run",
                    json={"user_code": "print(1)", "stdin": "", "language": "python"},
                )
            )
            deadline = time.monotonic() + 2.0
            while not started.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert started.is_set(), "/api/run never reached worker thread"

            t0 = time.monotonic()
            health_resp = await ac.get("/health")
            health_elapsed = time.monotonic() - t0
            assert health_resp.status_code == 200
            assert health_resp.json().get("status") == "OK"
            assert health_elapsed < 0.5, f"/health was delayed by event-loop blocking ({health_elapsed:.3f}s)"

            release.set()
            run_resp = await run_task
            assert run_resp.status_code == 200
            assert run_resp.json()["ok"] is True

    asyncio.run(_run_concurrently())


def test_sandbox_aborts_retries_when_8s_budget_exceeded(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)

    clock = {"now": 100.0}
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock["now"])

    sleep_calls = []
    monkeypatch.setattr(runner.time, "sleep", lambda sec: sleep_calls.append(sec))

    post_calls = []

    def slow_upstream_503(url, json=None, headers=None):
        post_calls.append(url)
        clock["now"] += 8.5  # Exceeds the 8.0s total time budget on the first call
        return _fake_response(503, text="upstream busy")

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", slow_upstream_503)

    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    resp = client.post(
        "/api/run",
        json={"user_code": "print(1)", "stdin": "", "language": "python"},
    )
    assert resp.status_code == 503
    assert resp.json() == {
        "error": "sandbox_busy",
        "message": "Sandbox is temporarily busy — click Run again in a few seconds.",
        "retry_after": 3,
    }
    assert len(post_calls) == 1, "Retries must abort immediately once 8.0s budget is exceeded"
    assert sleep_calls == []


def test_production_never_allows_local_sandbox_even_with_docker_flag(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DOCKER_MULTI_RUNTIME", "true")
    monkeypatch.setenv("ALLOW_LOCAL_SANDBOX", "true")
    assert runner._allow_local_sandbox() is False

    # Without remote sandbox config in production, execution must fail closed (never spawn subprocess)
    monkeypatch.setattr(sandbox.judge, "_has_remote_sandbox_config", lambda: False)
    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    resp = client.post(
        "/api/run",
        json={"user_code": "print('should_not_run')", "stdin": "", "language": "python"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["error_type"] == "sandbox"
    assert "unavailable" in body["stderr"].lower()

    # Non-production local dev/tests still honor ALLOW_LOCAL_SANDBOX / DOCKER_MULTI_RUNTIME
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert runner._allow_local_sandbox() is True
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    assert runner._allow_local_sandbox() is True
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)
    assert runner._allow_local_sandbox() is False
