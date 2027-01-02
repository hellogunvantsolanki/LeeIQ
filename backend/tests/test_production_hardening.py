from datetime import datetime, timedelta, timezone
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.chdir(BACKEND_DIR)

import database  # noqa: E402
import main  # noqa: E402
import core.auth  # noqa: E402
import routers.execution  # noqa: E402


def _setup_isolated_runtime(tmp_path, monkeypatch):
    temp_runtime = tmp_path / "runtime_state.db"
    monkeypatch.setattr(database, "RUNTIME_DB_PATH", temp_runtime)
    monkeypatch.setattr(database, "_RUNTIME_WAL_INITIALIZED_PATHS", set())
    monkeypatch.setattr(database, "SUPABASE_URL", "")
    monkeypatch.setattr(database, "SUPABASE_KEY", "")
    monkeypatch.setattr(database, "SUPABASE_SERVICE_ROLE_KEY", "")
    database.ensure_runtime_db()
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    with main._PUBLIC_PROFILE_RATE_LOCK:
        main._PUBLIC_PROFILE_RATE_BUCKETS.clear()
    return temp_runtime


def test_unauthenticated_endpoints_and_forged_user_id_ignored(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    assert client.get("/api/profile/me").status_code == 401
    assert client.post("/api/sessions/start", json={"mode": "interview", "problem_id": 1}).status_code == 401
    assert client.post("/submit-patch", json={"problem_id": 1, "user_code": "print(1)"}).status_code == 401

    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    real_uid = "11111111-1111-4111-8111-111111111111"
    forged_uid = "22222222-2222-4222-8222-222222222222"

    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": real_uid, "username": "RealUser"} if tok == "real-tok" else None,
    )
    async def _stub_p1(**kwargs):
        return {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.5, "runtime_ms": 12}}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_p1)

    prob1 = client.get("/problems/1?mode=practice").json()
    fixed = prob1["buggy_code"].replace("range(1, n)", "range(1, n + 1)")
    resp = client.post(
        "/submit-patch",
        headers={"Authorization": "Bearer real-tok"},
        json={
            "problem_id": 1,
            "user_code": fixed,
            "language": "python",
            "mode": "practice",
            "user_id": forged_uid,
            "time_seconds": 1,
            "elapsed_seconds": 1,
            "time_taken": 1,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["passed"] is True
    assert body["profile"]["id"] == real_uid
    assert body["xp_awarded"] > 0

    # Forged UID must never receive any XP or profile mutations
    assert database.fetch_user_profile(forged_uid) is None


def test_idempotent_xp_prevents_duplicate_rewards(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    uid = "33333333-3333-4333-8333-333333333333"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "IdempotentDev"},
    )
    async def _stub_p2(**kwargs):
        return {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.25, "runtime_ms": 10}}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_p2)

    prob1 = client.get("/problems/1?mode=practice").json()
    fixed = prob1["buggy_code"].replace("range(1, n)", "range(1, n + 1)")
    headers = {"Authorization": "Bearer valid"}

    first = client.post(
        "/submit-patch",
        headers=headers,
        json={"problem_id": 1, "user_code": fixed, "language": "python", "mode": "practice"},
    )
    assert first.status_code == 200
    first_data = first.json()
    assert first_data["passed"] is True
    first_xp = first_data["xp_awarded"]
    first_total_score = first_data["profile"]["score"]
    assert first_xp > 0

    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    second = client.post(
        "/submit-patch",
        headers=headers,
        json={"problem_id": 1, "user_code": fixed, "language": "python", "mode": "practice"},
    )
    assert second.status_code == 200
    second_data = second.json()
    assert second_data["passed"] is True
    assert second_data["xp_awarded"] == 0
    assert second_data["profile"]["already_solved"] is True
    assert second_data["profile"]["score"] == first_total_score
    assert second_data["profile"]["solves"] == 1

    # Both submissions are recorded in audit history while XP stayed strictly idempotent
    me = client.get("/api/profile/me", headers=headers).json()
    assert me["total_xp"] == first_total_score
    assert me["practice_solved"] == 1
    assert len(me["recent_submissions"]) == 2
    assert me["recent_submissions"][0]["xp_awarded"] == 0


def test_interview_server_timer_validation_and_refresh_resume(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    uid = "44444444-4444-4444-8444-444444444444"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "TimedCandidate"},
    )
    async def _stub_p3(**kwargs):
        return {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.0, "runtime_ms": 15}}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_p3)

    headers = {"Authorization": "Bearer valid"}
    # Calling /api/sessions/start twice must resume exact existing session (no clock reset on refresh)
    s1 = client.post("/api/sessions/start", headers=headers, json={"mode": "interview", "problem_id": 1}).json()
    s2 = client.post("/api/sessions/start", headers=headers, json={"mode": "interview", "problem_id": 1}).json()
    assert s1["session_id"] == s2["session_id"]
    assert s1["started_at"] == s2["started_at"]
    assert s1["expires_at"] == s2["expires_at"]

    # Backdate started_at by 120s while staying within expires_at -> server ignores client time_taken=1
    started_120s_ago = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
    expires_future = (datetime.now(timezone.utc) + timedelta(seconds=480)).isoformat().replace("+00:00", "Z")
    conn = database.get_runtime_connection()
    conn.execute(
        "UPDATE interview_sessions SET started_at = ?, expires_at = ? WHERE id = ?",
        (started_120s_ago, expires_future, s1["session_id"]),
    )
    conn.commit()
    conn.close()

    int_p1 = client.get("/problems/1?mode=interview", headers=headers).json()
    assert int_p1["locked"] is False
    # Make a tiny 1-char minimal edit on interview #1 starter so validate_minimal_patch passes
    edited_int = int_p1["buggy_code"].replace("\n", " \n", 1) if "\n" in int_p1["buggy_code"] else int_p1["buggy_code"] + " "
    ok_submit = client.post(
        "/submit-patch",
        headers=headers,
        json={
            "problem_id": 1,
            "user_code": edited_int,
            "language": "python",
            "mode": "interview",
            "session_id": s1["session_id"],
            "time_taken": 1,
            "time_seconds": 1,
        },
    )
    assert ok_submit.status_code == 200
    ok_data = ok_submit.json()
    assert ok_data["passed"] is True
    assert ok_data["elapsed_seconds"] >= 119
    # Speed bonus cutoff is 60s -> with server elapsed >= 119s, bonus=0 => base 110 pts (NOT 169)
    assert ok_data["xp_awarded"] == 110

    # Expired session past expires_at + 10s grace buffer on problem #2 must be rejected with 0 XP
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    s_exp = client.post("/api/sessions/start", headers=headers, json={"mode": "interview", "problem_id": 2}).json()
    int_p2 = client.get("/problems/2?mode=interview", headers=headers).json()
    edited_int2 = int_p2["buggy_code"].replace("\n", " \n", 1) if "\n" in int_p2["buggy_code"] else int_p2["buggy_code"] + " "
    past_start = (datetime.now(timezone.utc) - timedelta(seconds=900)).isoformat().replace("+00:00", "Z")
    past_exp = (datetime.now(timezone.utc) - timedelta(seconds=25)).isoformat().replace("+00:00", "Z")
    conn = database.get_runtime_connection()
    conn.execute(
        "UPDATE interview_sessions SET started_at = ?, expires_at = ? WHERE id = ?",
        (past_start, past_exp, s_exp["session_id"]),
    )
    conn.commit()
    conn.close()

    # Once session expired, GET /problems/2?mode=interview re-locks the source code
    locked_after_exp = client.get("/problems/2?mode=interview", headers=headers).json()
    assert locked_after_exp["locked"] is True
    assert locked_after_exp["buggy_code"] == ""
    late_submit = client.post(
        "/submit-patch",
        headers=headers,
        json={
            "problem_id": 2,
            "user_code": edited_int2,
            "language": "python",
            "mode": "interview",
            "session_id": s_exp["session_id"],
            "time_taken": 1,
        },
    )
    assert late_submit.status_code == 200
    late_data = late_submit.json()
    assert late_data["passed"] is False
    assert late_data["status"] == "timed_out"
    assert late_data["xp_awarded"] == 0
    assert database.fetch_user_profile(uid)["score"] == 110


def test_live_leaderboard_and_profile_me_empty_and_populated(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    # Empty leaderboard returns zero dummy/static entries
    empty_lb = client.get("/api/leaderboard").json()
    assert empty_lb["total"] == 0
    assert empty_lb["leaderboard"] == []

    uid = "55555555-5555-4555-8555-555555555555"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "FreshDev"},
    )
    headers = {"Authorization": "Bearer valid"}

    # Brand new user sees clean zeroed empty state
    empty_me = client.get("/api/profile/me", headers=headers).json()
    assert empty_me["total_solved"] == 0
    assert empty_me["total_xp"] == 0
    assert empty_me["rank"] is None
    assert empty_me["recent_submissions"] == []
    assert set(empty_me["difficulty_breakdown"].keys()) == {"Very Easy", "Easy", "Medium", "Hard"}

    # Populate real solve in Practice Very Easy (#1643)
    async def _stub_p4(**kwargs):
        return {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.0, "runtime_ms": 8}}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_p4)
    ve = client.get("/problems/1643?mode=practice").json()
    client.post(
        "/submit-patch",
        headers=headers,
        json={"problem_id": 1643, "user_code": ve["buggy_code"].replace("//", "/"), "language": "python", "mode": "practice"},
    )

    pop_me = client.get("/api/profile/me", headers=headers).json()
    assert pop_me["total_solved"] == 1
    assert pop_me["practice_solved"] == 1
    assert pop_me["interview_solved"] == 0
    assert pop_me["difficulty_breakdown"]["Very Easy"]["solved"] == 1
    assert pop_me["rank"] == 1
    assert len(pop_me["recent_submissions"]) == 1
    assert pop_me["recent_submissions"][0]["status"] == "passed"
    assert "email" not in pop_me

    lb = client.get("/api/leaderboard?limit=10&offset=0").json()
    assert lb["total"] == 1
    assert lb["leaderboard"][0]["username"] == "FreshDev"
    assert lb["leaderboard"][0]["practice_solved"] == 1
    assert lb["leaderboard"][0]["interview_solved"] == 0
    assert "email" not in lb["leaderboard"][0]


def test_leaderboard_batched_supabase_mode_counts_survive_empty_sqlite(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(database, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(database, "SUPABASE_KEY", "anon-key")
    monkeypatch.setattr(database, "SUPABASE_SERVICE_ROLE_KEY", "srv-key")

    uid_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    uid_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    class _FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    calls = {"profiles": 0, "solves": 0}

    def fake_get(path, params=None, headers=None, **kwargs):
        params = params or {}
        if path == "/rest/v1/user_profiles":
            calls["profiles"] += 1
            return _FakeResp(
                200,
                [
                    {
                        "id": uid_a,
                        "username": "CloudAlice",
                        "score": 900,
                        "streak": 2,
                        "max_streak": 9,
                        "solves": 6,
                        "tier": "Bug Hunter III",
                    },
                    {
                        "id": uid_b,
                        "username": "CloudBob",
                        "score": 250,
                        "streak": 0,
                        "max_streak": 4,
                        "solves": 1,
                        "tier": "free",
                    },
                ],
            )
        if path == "/rest/v1/user_solves":
            calls["solves"] += 1
            # Single batched IN filter query — never N+1 per user
            assert str(params.get("user_id", "")).startswith("in.(")
            assert uid_a in params["user_id"] and uid_b in params["user_id"]
            return _FakeResp(
                200,
                [
                    {"user_id": uid_a, "mode": "practice"},
                    {"user_id": uid_a, "mode": "practice"},
                    {"user_id": uid_a, "mode": "interview"},
                    {"user_id": uid_a, "mode": "real_world"},
                    {"user_id": uid_a, "mode": "real_world"},
                    {"user_id": uid_a, "mode": "real_world"},
                    {"user_id": uid_b, "mode": "interview"},
                ],
            )
        return _FakeResp(404, [])

    monkeypatch.setattr(database._SUPABASE_HTTP, "get", fake_get)

    client = TestClient(main.app)
    resp = client.get("/api/leaderboard?limit=50&offset=0")
    assert resp.status_code == 200
    data = resp.json()

    assert calls["solves"] == 1
    assert data["total"] == 2

    alice, bob = data["leaderboard"]
    assert alice["username"] == "CloudAlice"
    assert alice["practice_solved"] == 2
    assert alice["interview_solved"] == 1
    assert alice["real_world_solved"] == 3
    assert alice["max_streak"] == 9

    assert bob["username"] == "CloudBob"
    assert bob["practice_solved"] == 0
    assert bob["interview_solved"] == 1
    assert bob["real_world_solved"] == 0
    assert bob["max_streak"] == 4


def test_max_streak_persists_to_supabase_and_public_profile(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(database, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(database, "SUPABASE_KEY", "anon-key")
    monkeypatch.setattr(database, "SUPABASE_SERVICE_ROLE_KEY", "srv-key")

    uid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    today_ist, _ = database.get_ist_today_yesterday()
    two_days_ago_ist = (
        datetime.strptime(today_ist, "%Y-%m-%d").date() - timedelta(days=2)
    ).isoformat()

    cloud_profiles = {
        uid: {
            "id": uid,
            "username": "StreakCloud",
            "score": 700,
            "streak": 7,
            "max_streak": 7,
            "last_streak_date": two_days_ago_ist,
            "solves": 7,
            "tier": "Bug Hunter II",
        }
    }
    cloud_solves = [
        {
            "user_id": uid,
            "mode": "practice",
            "problem_id": 1,
            "best_points": 120,
            "best_grade": "Surgical",
            "solved_at": f"{two_days_ago_ist}T10:00:00Z",
        }
    ]
    posted_profiles = []

    class _FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    def fake_get(path, params=None, headers=None, **kwargs):
        params = params or {}
        if path == "/rest/v1/user_profiles":
            if params.get("id") == f"eq.{uid}":
                row = cloud_profiles.get(uid)
                return _FakeResp(200, [row] if row else [])
            if params.get("username") == "eq.StreakCloud":
                row = cloud_profiles.get(uid)
                return _FakeResp(200, [row] if row else [])
            return _FakeResp(200, list(cloud_profiles.values()))
        if path == "/rest/v1/user_solves":
            rows = cloud_solves
            pid_param = params.get("problem_id")
            if isinstance(pid_param, str) and pid_param.startswith("eq."):
                target_pid = int(pid_param[3:])
                rows = [r for r in rows if int(r.get("problem_id", -1)) == target_pid]
            mode_param = params.get("mode")
            if isinstance(mode_param, str) and mode_param.startswith("eq."):
                target_mode = mode_param[3:]
                rows = [r for r in rows if r.get("mode") == target_mode]
            return _FakeResp(200, rows)
        return _FakeResp(404, [])

    def fake_post(path, params=None, json=None, headers=None, **kwargs):
        if path == "/rest/v1/user_profiles" and isinstance(json, dict):
            posted_profiles.append(dict(json))
            existing = cloud_profiles.get(json["id"], {})
            merged = {**existing, **json}
            merged["max_streak"] = max(
                int(existing.get("max_streak") or 0),
                int(json.get("max_streak") or 0),
                int(json.get("streak") or 0),
            )
            cloud_profiles[json["id"]] = merged
            return _FakeResp(201, [])
        if path == "/rest/v1/user_solves" and isinstance(json, dict):
            dup = any(
                s.get("user_id") == json.get("user_id")
                and s.get("mode") == json.get("mode")
                and s.get("problem_id") == json.get("problem_id")
                for s in cloud_solves
            )
            if dup:
                return _FakeResp(201, [])
            cloud_solves.append(dict(json))
            return _FakeResp(201, [dict(json)])
        return _FakeResp(201, [])

    monkeypatch.setattr(database._SUPABASE_HTTP, "get", fake_get)
    monkeypatch.setattr(database._SUPABASE_HTTP, "post", fake_post)

    # 1. Solve after missed day -> streak restarts at 1, but max_streak=7 is preserved in Supabase write
    res = database.record_user_solve(
        user_id=uid,
        username="StreakCloud",
        time_seconds=12,
        problem_id=2,
        mode="practice",
    )
    assert res["streak"] == 1
    assert res["max_streak"] == 7
    assert posted_profiles[-1]["max_streak"] == 7
    assert posted_profiles[-1]["streak"] == 1

    # 2. Explicit streak reset to 0 still persists max_streak=7 to Supabase
    database.reset_user_streak(uid, username="StreakCloud")
    assert posted_profiles[-1]["streak"] == 0
    assert posted_profiles[-1]["max_streak"] == 7

    # 3. Simulate Render restart by wiping local runtime SQLite completely
    fresh_runtime = tmp_path / "post_restart_runtime.db"
    monkeypatch.setattr(database, "RUNTIME_DB_PATH", fresh_runtime)
    monkeypatch.setattr(database, "_RUNTIME_WAL_INITIALIZED_PATHS", set())
    database.ensure_runtime_db()

    loaded = database.fetch_user_profile(uid)
    assert loaded["streak"] == 0
    assert loaded["max_streak"] == 7

    client = TestClient(main.app)
    pub_by_uid = client.get(f"/api/users/{uid}/public-profile")
    assert pub_by_uid.status_code == 200
    pub_data = pub_by_uid.json()
    # Public profile derives active streak from solve history (today's #2 solve => 1) while preserving max_streak=7
    assert pub_data["profile"]["current_streak"] == 1
    assert pub_data["profile"]["best_streak"] == 7
    assert pub_data["profile"]["max_streak"] == 7

    pub_by_name = client.get("/api/profile/StreakCloud")
    assert pub_by_name.status_code == 200
    assert pub_by_name.json()["profile"]["best_streak"] == 7
    assert pub_by_name.json()["profile"]["max_streak"] == 7


def test_static_catalog_cache_and_leaderboard_invalidation(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    database.clear_catalog_cache()
    database.invalidate_leaderboard_cache()

    open_calls = {"count": 0}
    orig_get_conn = database.get_catalog_connection

    def counting_conn(mode=None):
        open_calls["count"] += 1
        return orig_get_conn(mode)

    monkeypatch.setattr(database, "get_catalog_connection", counting_conn)

    client = TestClient(main.app)
    r1 = client.get("/problems?mode=practice&limit=25")
    r2 = client.get("/problems?mode=practice&limit=25")
    r3 = client.get("/problems/1?mode=practice")
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
    # Practice snapshot loads once and serves repeated catalog/detail lookups from memory
    assert open_calls["count"] == 1

    lb_before = client.get("/api/leaderboard").json()
    assert lb_before["total"] == 0

    uid = "66666666-6666-4666-8666-666666666666"
    res = database.record_user_solve(
        user_id=uid,
        username="CacheBreaker",
        time_seconds=10,
        problem_id=1,
        mode="practice",
    )
    assert res["points_earned"] > 0

    # Leaderboard TTL cache must be invalidated immediately on solve
    lb_after = client.get("/api/leaderboard").json()
    assert lb_after["total"] == 1
    assert lb_after["leaderboard"][0]["username"] == "CacheBreaker"
    assert lb_after["leaderboard"][0]["score"] == res["score"]


def test_jwt_cache_clamps_to_token_exp_and_rejects_expired(monkeypatch):
    import base64
    import json as _json
    import time as _time

    with database._TOKEN_CACHE_LOCK:
        database._TOKEN_CACHE.clear()

    def make_jwt(exp_ts):
        hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
        pay = base64.urlsafe_b64encode(_json.dumps({"sub": "77777777-7777-4777-8777-777777777777", "exp": exp_ts}).encode()).decode().rstrip("=")
        return f"{hdr}.{pay}.sigpart_long_enough_for_check"

    auth_calls = {"count": 0}
    soon_exp = _time.time() + 1.5
    valid_tok = make_jwt(soon_exp)

    class _FakeResp:
        def __init__(self, status_code, data):
            self.status_code = status_code
            self._data = data

        def json(self):
            return self._data

    def fake_auth_get(path, headers=None, **kwargs):
        auth_calls["count"] += 1
        return _FakeResp(
            200,
            {"id": "77777777-7777-4777-8777-777777777777", "email": "jwt@leeiq.dev", "user_metadata": {"full_name": "JwtUser"}},
        )

    monkeypatch.setattr(database._SUPABASE_HTTP, "get", fake_auth_get)

    u1 = database.verify_supabase_token(valid_tok)
    u2 = database.verify_supabase_token(valid_tok)
    assert u1 and u1["username"] == "JwtUser"
    assert u2 and u2["id"] == u1["id"]
    assert auth_calls["count"] == 1  # Second read served from cache

    import hashlib
    tok_hash = hashlib.sha256(valid_tok.encode("utf-8")).hexdigest()
    cached_exp, _ = database._TOKEN_CACHE[tok_hash]
    assert cached_exp <= soon_exp + 1e-6

    # Expired token fails fast without hitting Supabase Auth or reading stale cache
    expired_tok = make_jwt(_time.time() - 10)
    assert database.verify_supabase_token(expired_tok) is None
    assert auth_calls["count"] == 1


def test_concurrent_double_submit_awards_xp_only_once(tmp_path, monkeypatch):
    import threading
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    _setup_isolated_runtime(tmp_path, monkeypatch)
    uid = "88888888-8888-4888-8888-888888888888"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "RaceSprinter"},
    )
    # Bypass IP rate-limit bucket so all concurrent requests race cleanly into submit finalization
    monkeypatch.setattr(routers.execution, "_check_bucket_rate_limit", lambda **kwargs: None)

    barrier = threading.Barrier(4)

    def slow_pass_eval(**kwargs):
        barrier.wait(timeout=3)
        _time.sleep(0.05)
        return {
            "passed": True,
            "message": "All Passed",
            "patch_metrics": {"grade": "Surgical", "multiplier": 1.25, "runtime_ms": 12},
        }

    from fastapi.concurrency import run_in_threadpool

    async def slow_pass_eval_async(**kwargs):
        return await run_in_threadpool(slow_pass_eval, **kwargs)

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", slow_pass_eval_async)

    client = TestClient(main.app)
    p1 = client.get("/problems/1?mode=practice").json()
    edited = p1["buggy_code"].replace("\n", " \n", 1) if "\n" in p1["buggy_code"] else p1["buggy_code"] + " "
    headers = {"Authorization": "Bearer race-token"}

    def fire_submit(idx):
        return client.post(
            "/api/submit",
            headers=headers,
            json={"problem_id": 1, "user_code": edited, "language": "python", "mode": "practice"},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(fire_submit, range(4)))

    assert all(r.status_code == 200 for r in responses)
    payloads = [r.json() for r in responses]
    assert all(p["passed"] is True for p in payloads)

    xp_list = [p["xp_awarded"] for p in payloads]
    awarded_nonzero = [x for x in xp_list if x > 0]
    assert len(awarded_nonzero) == 1
    assert sum(xp_list) == awarded_nonzero[0]

    profile = database.fetch_user_profile(uid)
    assert profile["solves"] == 1
    assert profile["score"] == awarded_nonzero[0]


def test_interview_mode_locked_until_session_starts(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    uid = "99999999-9999-4999-8999-999999999999"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "LockTester"},
    )
    headers = {"Authorization": "Bearer lock-token"}

    # 1. Public catalog listing stays accessible without revealing buggy_code
    cat_list = client.get("/problems?mode=interview&limit=10")
    assert cat_list.status_code == 200
    assert len(cat_list.json()["problems"]) == 10

    # 2. Unauthenticated & unstarted authenticated GET /problems/1?mode=interview stay locked
    anon_detail = client.get("/problems/1?mode=interview").json()
    assert anon_detail["locked"] is True
    assert anon_detail["buggy_code"] == ""
    assert anon_detail["test_cases"] == []
    assert anon_detail["hint"] is None
    assert anon_detail["time_limit_seconds"] > 0

    auth_locked = client.get("/problems/1?mode=interview", headers=headers).json()
    assert auth_locked["locked"] is True
    assert auth_locked["buggy_code"] == ""

    # 3. Hint endpoint also refuses interview hints before session start
    with main._HINT_RATE_LOCK:
        main._HINT_RATE_BUCKETS.clear()
    locked_hint = client.post("/get-hint", headers=headers, json={"problem_id": 1, "mode": "interview"})
    assert locked_hint.status_code == 403

    # 4. Starting server timer unlocks buggy_code, test_cases, hints, and returns active session
    sess = client.post("/api/sessions/start", headers=headers, json={"mode": "interview", "problem_id": 1})
    assert sess.status_code == 200
    assert sess.json()["status"] == "active"

    unlocked = client.get("/problems/1?mode=interview", headers=headers).json()
    assert unlocked["locked"] is False
    assert unlocked["buggy_code"]
    assert unlocked["session"]["session_id"] == sess.json()["session_id"]

    with main._HINT_RATE_LOCK:
        main._HINT_RATE_BUCKETS.clear()
    unlocked_hint = client.post("/get-hint", headers=headers, json={"problem_id": 1, "mode": "interview"})
    assert unlocked_hint.status_code == 200
    assert unlocked_hint.json()["hint"]


def test_trust_cf_headers_toggle_and_ip_resolution(monkeypatch):
    from starlette.requests import Request
    from core.rate_limit import _get_client_ip

    def _make_req(headers, client_ip="127.0.0.1"):
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
            "client": (client_ip, 12345),
        }
        return Request(scope)

    req = _make_req(
        {
            "CF-Connecting-IP": "198.51.100.10",
            "True-Client-IP": "198.51.100.20",
            "X-Forwarded-For": "203.0.113.55",
        }
    )

    monkeypatch.setenv("TRUST_CF_HEADERS", "true")
    assert _get_client_ip(req) == "198.51.100.10"

    monkeypatch.setenv("TRUST_CF_HEADERS", "false")
    assert _get_client_ip(req) == "203.0.113.55"

    req_no_xff = _make_req(
        {"CF-Connecting-IP": "198.51.100.10", "True-Client-IP": "198.51.100.20"},
        client_ip="192.0.2.99",
    )
    assert _get_client_ip(req_no_xff) == "192.0.2.99"


def test_lifespan_sets_anyio_thread_limiter(monkeypatch):
    import asyncio
    import anyio
    import core.config

    async def _enter_lifespan():
        async with main.lifespan(main.app):
            return anyio.to_thread.current_default_thread_limiter().total_tokens

    monkeypatch.setenv("ANYIO_THREAD_LIMIT", "137")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert asyncio.run(_enter_lifespan()) == 137

    monkeypatch.setenv("ANYIO_THREAD_LIMIT", "10")
    assert core.config._get_anyio_thread_limit() == 40

    monkeypatch.setenv("ANYIO_THREAD_LIMIT", "999")
    assert core.config._get_anyio_thread_limit() == 200


def test_production_env_guards_and_cache_limits(monkeypatch):
    import pytest
    import ai_generator

    assert database._TOKEN_CACHE_MAX_SIZE == 10000
    assert database._TOKEN_CACHE_TTL_SEC == 180.0

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SUPABASE_URL"):
        database.validate_production_supabase_env()

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-key")
    database.validate_production_supabase_env()

    # In production, _load_env_key must not fall back to scanning backend/.env for AIza... keys
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "VITE_GEMINI_API_KEY", "API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert ai_generator._load_env_key() == ""


def test_per_user_submit_and_run_cooldown_with_retry_after_and_pruning(monkeypatch):
    import threading
    import time as _time
    from collections import deque
    import core.rate_limit

    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()

    monkeypatch.setenv("SUBMIT_COOLDOWN_SEC", "4.0")
    monkeypatch.setenv("RUN_COOLDOWN_SEC", "2.0")

    tokens = {
        "tok-a": {"id": "aaaa0000-0000-0000-0000-000000000001", "username": "UserA"},
        "tok-b": {"id": "bbbb0000-0000-0000-0000-000000000002", "username": "UserB"},
    }
    monkeypatch.setattr(core.auth, "verify_supabase_token", lambda tok: tokens.get(tok))

    eval_calls = {"count": 0}
    run_calls = {"count": 0}

    async def _stub_eval(**kwargs):
        eval_calls["count"] += 1
        return {"passed": False, "message": "Stubbed eval"}

    def _stub_run(**kwargs):
        run_calls["count"] += 1
        return {"ok": True, "stdout": "hi\n", "stderr": "", "runtime_ms": 1}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_eval)
    monkeypatch.setattr(routers.execution, "run_custom_code", _stub_run)
    monkeypatch.setattr(routers.execution, "validate_minimal_patch", lambda *a, **kw: {"valid": True})

    client = TestClient(main.app)
    shared_ip_headers = {"CF-Connecting-IP": "198.51.100.77"}
    submit_payload = {"problem_id": 1, "user_code": "print('x')", "language": "python"}

    # User A first submit -> 200 (1 eval call)
    r1 = client.post("/submit-patch", json=submit_payload, headers={**shared_ip_headers, "Authorization": "Bearer tok-a"})
    assert r1.status_code == 200
    assert eval_calls["count"] == 1

    # User A immediate second submit -> 429 with Retry-After BEFORE touching sandbox
    r2 = client.post("/submit-patch", json=submit_payload, headers={**shared_ip_headers, "Authorization": "Bearer tok-a"})
    assert r2.status_code == 429
    assert int(r2.headers.get("Retry-After", "0")) >= 1
    assert "wait a moment" in r2.json()["detail"].lower()
    assert eval_calls["count"] == 1

    # User B behind the exact same CF-Connecting-IP is independent -> 200
    r3 = client.post("/submit-patch", json=submit_payload, headers={**shared_ip_headers, "Authorization": "Bearer tok-b"})
    assert r3.status_code == 200
    assert eval_calls["count"] == 2

    # /run honors per-user cooldown + Retry-After before touching sandbox
    run_payload = {"user_code": "print('hi')", "stdin": "", "language": "python"}
    ru1 = client.post("/run", json=run_payload, headers={**shared_ip_headers, "Authorization": "Bearer tok-a"})
    assert ru1.status_code == 200
    assert run_calls["count"] == 1
    ru2 = client.post("/run", json=run_payload, headers={**shared_ip_headers, "Authorization": "Bearer tok-a"})
    assert ru2.status_code == 429
    assert int(ru2.headers.get("Retry-After", "0")) >= 1
    assert run_calls["count"] == 1
    # Guest sharing the same IP gets separate IP-keyed bucket, then 429 on rapid repeat
    rg1 = client.post("/run", json=run_payload, headers=shared_ip_headers)
    assert rg1.status_code == 200
    rg2 = client.post("/run", json=run_payload, headers=shared_ip_headers)
    assert rg2.status_code == 429
    assert run_calls["count"] == 2

    # Periodic pruning evicts stale entries without needing >5000 keys
    test_lock = threading.Lock()
    test_buckets = {"stale-key": deque([_time.monotonic() - 300.0])}
    core.rate_limit._BUCKET_LAST_PRUNED[id(test_buckets)] = 0.0
    core.rate_limit._check_bucket_rate_limit(
        lock=test_lock,
        buckets=test_buckets,
        client_ip="fresh-key",
        min_interval=1.0,
        max_per_min=10,
        wait_msg="wait",
        cap_msg="cap",
    )
    assert "stale-key" not in test_buckets
    assert "fresh-key" in test_buckets


def test_sqlite_catalog_concurrency_pragmas(tmp_path, monkeypatch):
    import sqlite3

    temp_db = tmp_path / "catalog.db"
    init_conn = sqlite3.connect(temp_db)
    try:
        init_conn.execute("CREATE TABLE problems (id INTEGER PRIMARY KEY, title TEXT)")
        init_conn.commit()
    finally:
        init_conn.close()

    monkeypatch.setattr(database, "get_problem_db_path", lambda mode=None: temp_db)
    database._CATALOG_WAL_INITIALIZED_PATHS.discard(str(temp_db.resolve()))

    database.ensure_catalog_concurrency_pragmas()

    conn = database.get_catalog_connection("practice")
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        cache_size = conn.execute("PRAGMA cache_size;").fetchone()[0]
    finally:
        conn.close()

    assert str(journal_mode).lower() == "wal"
    assert int(busy_timeout) == 5000
    assert int(cache_size) == -16000
