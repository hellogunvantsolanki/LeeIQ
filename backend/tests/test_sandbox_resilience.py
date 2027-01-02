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
        clock["now"] += 10.5  # Exceeds the 10.0s total time budget on the first call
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
    assert len(post_calls) == 1, "Retries must abort immediately once 10.0s budget is exceeded"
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


def test_run_tests_single_bundled_request_hidden_flags_and_idempotency(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("SANDBOX_TOTAL_BUDGET_SEC", "10")
    monkeypatch.setenv("SANDBOX_PER_TEST_TIMEOUT_SEC", "2.0")
    monkeypatch.setenv("SANDBOX_CHECKER", "tokens")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)
    monkeypatch.delenv("DOCKER_MULTI_RUNTIME", raising=False)

    captured = []
    sleeps = []

    async def fake_async_sleep(sec):
        sleeps.append(sec)

    monkeypatch.setattr(asyncio, "sleep", fake_async_sleep)

    class _FakeAsyncClient:
        is_closed = False

        async def post(self, url, json=None, headers=None, timeout=None):
            captured.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
            req = httpx.Request("POST", url)
            if len(captured) == 1:
                return httpx.Response(503, text="busy", request=req)
            return httpx.Response(
                200,
                json={
                    "verdict": "accepted",
                    "score": 100,
                    "passed": 3,
                    "total": 3,
                    "submission": "sub_test_123",
                    "tests": [
                        {"verdict": "accepted", "hidden": False, "time": "0.042", "output": "6\n", "error": ""},
                        {"verdict": "accepted", "hidden": True},
                        {"verdict": "accepted", "hidden": True},
                    ],
                },
                request=req,
            )

    monkeypatch.setattr("sandbox.remote._get_async_sandbox_client", lambda: _FakeAsyncClient())

    tests = [
        {"input": "3\n", "expected_output": "6"},
        {"input": "5\n", "expected_output": "10"},
        {"input": "7\n", "expected_output": "14"},
    ]

    for lang, expected_compiler in [
        ("python", "python-3.14"),
        ("cpp", "g++-15-cpp20"),
        ("java", "openjdk-25"),
    ]:
        captured.clear()
        sleeps.clear()
        res = asyncio.run(
            runner.evaluate_patch_async(
                user_code="print(6)" if lang == "python" else "int main(){}",
                test_cases=tests,
                language=lang,
                starter_code="print(6)" if lang == "python" else "int main(){}",
            )
        )
        assert res["passed"] is True
        assert res["runtime_ms"] == 42
        assert res["execution_mode"] == "remote"
        assert "patch_metrics" in res
        # Retry reused exact same Idempotency-Key and single bundled /api/run-tests/ URL
        assert len(captured) == 2
        assert captured[0]["url"] == "https://api.onlinecompiler.io/api/run-tests/"
        assert captured[0]["headers"]["Idempotency-Key"] == captured[1]["headers"]["Idempotency-Key"]
        body = captured[0]["json"]
        assert body["compiler"] == expected_compiler
        assert body["checker"] == "tokens"
        assert body["time_limit"] == 2.0
        assert [t["hidden"] for t in body["tests"]] == [False, True, True]
        assert sleeps == [1.0]


def test_run_tests_verdict_mapping_never_leaks_hidden_data():
    tests = [
        {"input": "3\n", "expected_output": "6"},
        {"input": "SECRET_INPUT\n", "expected_output": "SECRET_EXPECTED"},
    ]

    # Hidden wrong_answer leaks zero secret input/expected/output
    hidden_wa = runner._map_run_tests_response(
        {
            "verdict": "wrong_answer",
            "passed": 1,
            "total": 2,
            "tests": [
                {"verdict": "accepted", "hidden": False, "time": "0.02", "output": "6\n"},
                {"verdict": "wrong_answer", "hidden": True, "output": "SECRET_ACTUAL"},
            ],
        },
        tests,
        per_test_timeout_sec=2.0,
    )
    assert hidden_wa["passed"] is False
    assert "Hidden Test Case 2" in hidden_wa["message"]
    assert "SECRET_INPUT" not in hidden_wa["message"]
    assert "SECRET_EXPECTED" not in hidden_wa["message"]
    assert "SECRET_ACTUAL" not in hidden_wa["message"]

    # Visible sample wrong_answer formats input/expected/received
    vis_wa = runner._map_run_tests_response(
        {
            "verdict": "wrong_answer",
            "passed": 0,
            "total": 2,
            "tests": [
                {"verdict": "wrong_answer", "hidden": False, "time": "0.02", "output": "99\n"},
                {"verdict": "wrong_answer", "hidden": True},
            ],
        },
        tests,
        per_test_timeout_sec=2.0,
    )
    assert vis_wa["passed"] is False
    assert "Expected: 6" in vis_wa["message"]
    assert "Received: 99" in vis_wa["message"]

    # Compilation error, TLE, MLE, and hidden runtime error
    ce = runner._map_run_tests_response(
        {"verdict": "compilation_error", "compile_error": "error: missing ;", "passed": 0, "total": 2, "tests": []},
        tests,
    )
    assert ce["passed"] is False and "Compilation Error" in ce["message"]

    tle = runner._map_run_tests_response(
        {
            "verdict": "time_limit_exceeded",
            "passed": 1,
            "total": 2,
            "tests": [{"verdict": "accepted", "hidden": False}, {"verdict": "time_limit_exceeded", "hidden": True}],
        },
        tests,
        per_test_timeout_sec=2.0,
    )
    assert tle["passed"] is False and "Time Limit Exceeded (2s)" in tle["message"]

    mle = runner._map_run_tests_response(
        {
            "verdict": "memory_limit_exceeded",
            "passed": 1,
            "total": 2,
            "tests": [{"verdict": "accepted", "hidden": False}, {"verdict": "memory_limit_exceeded", "hidden": True}],
        },
        tests,
    )
    assert mle["passed"] is False and "Memory Limit Exceeded" in mle["message"]

    re_hidden = runner._map_run_tests_response(
        {
            "verdict": "runtime_error",
            "passed": 1,
            "total": 2,
            "tests": [
                {"verdict": "accepted", "hidden": False},
                {"verdict": "runtime_error", "hidden": True, "error": "SECRET_TRACEBACK"},
            ],
        },
        tests,
    )
    assert re_hidden["passed"] is False
    assert "Runtime Error on Hidden Test Case 2" in re_hidden["message"]
    assert "SECRET_TRACEBACK" not in re_hidden["message"]


def test_run_tests_semaphore_limits_concurrency_to_one_lane_per_submission(monkeypatch):
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("MAX_REMOTE_CONCURRENCY", "2")
    monkeypatch.setenv("SANDBOX_TOTAL_BUDGET_SEC", "10")
    monkeypatch.delenv("ALLOW_LOCAL_SANDBOX", raising=False)

    state = {"active": 0, "peak": 0}

    class _SlowFakeAsyncClient:
        is_closed = False

        async def post(self, url, json=None, headers=None, timeout=None):
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            await asyncio.sleep(0.08)
            state["active"] -= 1
            return httpx.Response(
                200,
                json={
                    "verdict": "accepted",
                    "passed": 2,
                    "total": 2,
                    "tests": [{"verdict": "accepted", "hidden": False, "time": "0.01"}, {"verdict": "accepted", "hidden": True}],
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("sandbox.remote._get_async_sandbox_client", lambda: _SlowFakeAsyncClient())

    async def _run_five():
        tasks = [
            runner.evaluate_patch_async(
                user_code="print(1)",
                test_cases=[{"input": "", "expected_output": "1"}, {"input": "", "expected_output": "1"}],
                language="python",
            )
            for _ in range(5)
        ]
        return await asyncio.gather(*tasks)

    results = asyncio.run(_run_five())
    assert all(r["passed"] is True for r in results)
    assert state["peak"] == 2
