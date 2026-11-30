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
        main,
        "verify_supabase_token",
        lambda tok: {"id": real_uid, "username": "RealUser"} if tok == "real-tok" else None,
    )
    monkeypatch.setattr(
        main,
        "evaluate_patch",
        lambda **kwargs: {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.5, "runtime_ms": 12}},
    )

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
        main,
        "verify_supabase_token",
        lambda tok: {"id": uid, "username": "IdempotentDev"},
    )
    monkeypatch.setattr(
        main,
        "evaluate_patch",
        lambda **kwargs: {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.25, "runtime_ms": 10}},
    )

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
        main,
        "verify_supabase_token",
        lambda tok: {"id": uid, "username": "TimedCandidate"},
    )
    monkeypatch.setattr(
        main,
        "evaluate_patch",
        lambda **kwargs: {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.0, "runtime_ms": 15}},
    )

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

    int_p1 = client.get("/problems/1?mode=interview").json()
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
    past_start = (datetime.now(timezone.utc) - timedelta(seconds=900)).isoformat().replace("+00:00", "Z")
    past_exp = (datetime.now(timezone.utc) - timedelta(seconds=25)).isoformat().replace("+00:00", "Z")
    conn = database.get_runtime_connection()
    conn.execute(
        "UPDATE interview_sessions SET started_at = ?, expires_at = ? WHERE id = ?",
        (past_start, past_exp, s_exp["session_id"]),
    )
    conn.commit()
    conn.close()

    int_p2 = client.get("/problems/2?mode=interview").json()
    edited_int2 = int_p2["buggy_code"].replace("\n", " \n", 1) if "\n" in int_p2["buggy_code"] else int_p2["buggy_code"] + " "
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
        main,
        "verify_supabase_token",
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
    monkeypatch.setattr(
        main,
        "evaluate_patch",
        lambda **kwargs: {"passed": True, "message": "All Passed", "patch_metrics": {"grade": "Surgical", "multiplier": 1.0, "runtime_ms": 8}},
    )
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
