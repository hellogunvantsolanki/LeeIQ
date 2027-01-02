import asyncio
import os
import sys
import time
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.chdir(BACKEND_DIR)

import database  # noqa: E402
import main  # noqa: E402
import core.auth  # noqa: E402
import routers.execution  # noqa: E402


def test_slow_supabase_does_not_block_health_on_sync_and_async_routes(tmp_path, monkeypatch):
    """
    Simulates slow (0.35s) blocking Supabase auth & DB calls across both a `def` route
    (/api/leaderboard) and an `async def` route (/api/problems/1) while concurrently
    probing /health on the same ASGI event loop.
    """
    temp_runtime = tmp_path / "runtime_concurrency.db"
    monkeypatch.setattr(database, "RUNTIME_DB_PATH", temp_runtime)
    monkeypatch.setattr(database, "_RUNTIME_WAL_INITIALIZED_PATHS", set())
    database.ensure_runtime_db()

    import routers.profiles  # noqa: E402

    def slow_leaderboard(limit=50, offset=0, mode=None):
        time.sleep(0.35)
        return ({"total": 0, "limit": limit, "offset": offset, "leaderboard": []}, "MISS")

    def slow_verify(access_token):
        time.sleep(0.35)
        return {"id": "11111111-1111-4111-8111-111111111111", "username": "ConcurrentDev"}

    monkeypatch.setattr(routers.profiles, "fetch_leaderboard_page_with_cache_status", slow_leaderboard)
    monkeypatch.setattr(core.auth, "verify_supabase_token", slow_verify)

    async def _run_concurrent_probes():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            # 1. Slow `def` endpoint (/api/leaderboard) vs /health
            slow_lb_task = asyncio.create_task(ac.get("/api/leaderboard"))
            await asyncio.sleep(0.03)
            t0 = time.monotonic()
            health_res_1 = await ac.get("/health")
            health_dt_1 = time.monotonic() - t0
            lb_res = await slow_lb_task

            assert health_res_1.status_code == 200
            assert lb_res.status_code == 200
            assert health_dt_1 < 0.15

            # 2. Slow `async def` endpoint (/api/problems/1 with Supabase JWT check) vs /health
            slow_prob_task = asyncio.create_task(
                ac.get("/api/problems/1", headers={"Authorization": "Bearer valid_slow_tok_1234567890"})
            )
            await asyncio.sleep(0.03)
            t1 = time.monotonic()
            health_res_2 = await ac.get("/health")
            health_dt_2 = time.monotonic() - t1
            prob_res = await slow_prob_task

            assert health_res_2.status_code == 200
            assert prob_res.status_code == 200
            assert health_dt_2 < 0.15

            # 3. Slow `async def` /api/submit (slow Supabase JWT + slow solve persistence) vs /health
            with main._SUBMIT_RATE_LOCK:
                main._SUBMIT_RATE_BUCKETS.clear()

            def slow_solve_persist(*args, **kwargs):
                time.sleep(0.35)
                return {"score": 150, "streak": 1, "max_streak": 1, "solves": 1, "points_earned": 150}

            monkeypatch.setattr(routers.execution, "record_user_solve", slow_solve_persist)
            async def _stub_conc_pass(**kwargs):
                return {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.0}}

            monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_conc_pass)
            p1_starter = prob_res.json()["buggy_code"]
            edited = p1_starter.replace("\n", " \n", 1) if "\n" in p1_starter else p1_starter + " "

            slow_submit_task = asyncio.create_task(
                ac.post(
                    "/api/submit",
                    headers={"Authorization": "Bearer valid_slow_tok_1234567890"},
                    json={"problem_id": 1, "user_code": edited, "language": "python", "mode": "practice"},
                )
            )
            await asyncio.sleep(0.03)
            t2 = time.monotonic()
            health_res_3 = await ac.get("/health")
            health_dt_3 = time.monotonic() - t2
            sub_res = await slow_submit_task

            assert health_res_3.status_code == 200
            assert sub_res.status_code == 200
            assert health_dt_3 < 0.15

    asyncio.run(_run_concurrent_probes())
