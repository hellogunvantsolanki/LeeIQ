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
    monkeypatch.setattr(database, "_SUPABASE_SUBMISSIONS_DISABLED", False)
    database.invalidate_leaderboard_cache()
    database.ensure_runtime_db()
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    with main._PUBLIC_PROFILE_RATE_LOCK:
        main._PUBLIC_PROFILE_RATE_BUCKETS.clear()
    return temp_runtime


def test_reconciles_drifted_zero_score_across_all_endpoints_and_solves(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    uid = "91919191-1111-4111-8111-919191919191"
    monkeypatch.setattr(
        main,
        "verify_supabase_token",
        lambda tok: {"id": uid, "username": "DriftedHunter"},
    )
    monkeypatch.setattr(
        main,
        "evaluate_patch",
        lambda **kwargs: {
            "passed": True,
            "message": "All Passed",
            "patch_metrics": {"grade": "Surgical", "multiplier": 1.2, "runtime_ms": 9},
        },
    )

    # Seed drifted state: user_profiles.score=0 while 4 distinct solves exist
    # (3 with best_points in user_solves + 1 legacy solve with best_points=0 & +132 xp in user_submissions + duplicate pass log)
    conn = database.get_runtime_connection()
    conn.execute(
        "INSERT INTO user_profiles (id, username, streak, max_streak, score, solves, tier) VALUES (?, ?, 2, 2, 0, 0, 'free')",
        (uid, "DriftedHunter"),
    )
    conn.executemany(
        "INSERT INTO user_solves (user_id, mode, problem_id, best_points, best_grade, solved_at) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
        [
            (uid, "practice", 1, 120, "Surgical"),
            (uid, "practice", 2, 110, "Clean"),
            (uid, "interview", 1, 140, "Surgical"),
            (uid, "practice", 3, 0, "Refactor"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO user_submissions (
            id, user_id, mode, problem_id, problem_title, difficulty, language,
            status, elapsed_seconds, xp_awarded, patch_grade, session_id, created_at
        )
        VALUES (?, ?, ?, ?, ?, 'Medium', 'python', ?, 15, ?, 'Refactor', NULL, '2026-12-06T10:00:00Z')
        """,
        [
            ("sub-1", uid, "practice", 1, "P1", "passed", 120),
            ("sub-2", uid, "practice", 2, "P2", "passed", 110),
            ("sub-3", uid, "interview", 1, "I1", "passed", 140),
            ("sub-4", uid, "practice", 3, "P3", "passed", 132),
            # Duplicate passed submission for practice:3 must NOT double-count +132 xp
            ("sub-4-dup", uid, "practice", 3, "P3", "passed", 132),
        ],
    )
    conn.commit()
    conn.close()

    expected_initial_xp = 120 + 110 + 140 + 132  # 502
    headers = {"Authorization": "Bearer valid"}

    # 1. Profile Stats (/api/profile/me), Workspace (/profile/{uid}), Leaderboard (/api/leaderboard), Public Profile (/api/profile/{u})
    me_before = client.get("/api/profile/me", headers=headers).json()
    assert me_before["total_xp"] == expected_initial_xp
    assert me_before["score"] == expected_initial_xp
    assert me_before["total_solved"] == 4

    prof_before = client.get(f"/profile/{uid}", headers=headers).json()
    assert prof_before["total_xp"] == expected_initial_xp
    assert prof_before["score"] == expected_initial_xp

    lb_before = client.get("/api/leaderboard?limit=10&offset=0").json()
    assert lb_before["leaderboard"][0]["total_xp"] == expected_initial_xp
    assert lb_before["leaderboard"][0]["score"] == expected_initial_xp

    pub_before = client.get("/api/profile/DriftedHunter").json()
    assert pub_before["profile"]["total_xp"] == expected_initial_xp
    assert pub_before["profile"]["score"] == expected_initial_xp

    # 2. Solve a brand-new problem (practice #4) -> total_xp increments by exact awarded_xp
    prob4 = client.get("/problems/4?mode=practice").json()
    edited4 = prob4["buggy_code"].replace("\n", " \n", 1) if "\n" in prob4["buggy_code"] else prob4["buggy_code"] + " "
    submit_new = client.post(
        "/submit-patch",
        headers=headers,
        json={"problem_id": 4, "user_code": edited4, "language": "python", "mode": "practice"},
    )
    assert submit_new.status_code == 200
    new_data = submit_new.json()
    awarded = int(new_data["xp_awarded"])
    assert awarded > 0
    expected_after_new = expected_initial_xp + awarded
    assert new_data["profile"]["total_xp"] == expected_after_new
    assert new_data["profile"]["score"] == expected_after_new

    me_after = client.get("/api/profile/me", headers=headers).json()
    lb_after = client.get("/api/leaderboard?limit=10&offset=0").json()
    assert me_after["total_xp"] == expected_after_new
    assert lb_after["leaderboard"][0]["total_xp"] == expected_after_new

    # 3. Re-solve already solved problem (practice #1) -> +0 duplicate XP and total_xp stays exact
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    prob1 = client.get("/problems/1?mode=practice").json()
    edited1 = prob1["buggy_code"].replace("range(1, n)", "range(1, n + 1)")
    submit_dup = client.post(
        "/submit-patch",
        headers=headers,
        json={"problem_id": 1, "user_code": edited1, "language": "python", "mode": "practice"},
    )
    assert submit_dup.status_code == 200
    dup_data = submit_dup.json()
    assert dup_data["xp_awarded"] == 0
    assert dup_data["profile"]["already_solved"] is True
    assert dup_data["profile"]["total_xp"] == expected_after_new

    me_dup = client.get("/api/profile/me", headers=headers).json()
    lb_dup = client.get("/api/leaderboard?limit=10&offset=0").json()
    assert me_dup["total_xp"] == expected_after_new
    assert lb_dup["leaderboard"][0]["total_xp"] == expected_after_new


def test_supabase_cloud_drifted_zero_score_reconciles_on_profile_and_leaderboard(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(database, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(database, "SUPABASE_KEY", "anon-key")
    monkeypatch.setattr(database, "SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")

    uid = "92929292-2222-4222-8222-929292929292"
    monkeypatch.setattr(
        main,
        "verify_supabase_token",
        lambda tok: {"id": uid, "username": "CloudDrifted"},
    )

    class _FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    profile_row = {
        "id": uid,
        "username": "CloudDrifted",
        "score": 0,
        "streak": 1,
        "max_streak": 1,
        "solves": 2,
        "tier": "free",
    }

    def fake_get(path, params=None, headers=None, **kwargs):
        if path == "/rest/v1/user_profiles":
            return _FakeResp(200, [dict(profile_row)])
        if path == "/rest/v1/user_solves":
            return _FakeResp(
                200,
                [
                    {"user_id": uid, "mode": "practice", "problem_id": 10, "best_points": 132, "best_grade": "Surgical", "solved_at": "2026-12-06T08:00:00Z"},
                    {"user_id": uid, "mode": "practice", "problem_id": 11, "best_points": 0, "best_grade": "Refactor", "solved_at": "2026-12-06T09:00:00Z"},
                ],
            )
        if path == "/rest/v1/user_submissions":
            return _FakeResp(
                200,
                [
                    {"id": "s1", "user_id": uid, "mode": "practice", "problem_id": 10, "problem_title": "Bug 10", "difficulty": "Medium", "language": "python", "status": "passed", "elapsed_seconds": 12, "xp_awarded": 132, "patch_grade": "Surgical", "created_at": "2026-12-06T08:00:00Z"},
                    {"id": "s2", "user_id": uid, "mode": "practice", "problem_id": 11, "problem_title": "Bug 11", "difficulty": "Easy", "language": "python", "status": "passed", "elapsed_seconds": 18, "xp_awarded": 125, "patch_grade": "Clean", "created_at": "2026-12-06T09:00:00Z"},
                ],
            )
        return _FakeResp(200, [])

    upserted_scores = []

    def fake_post(path, params=None, json=None, headers=None, **kwargs):
        if path == "/rest/v1/user_profiles" and isinstance(json, dict):
            upserted_scores.append(json.get("score"))
            profile_row["score"] = json.get("score", profile_row["score"])
        return _FakeResp(204, None)

    monkeypatch.setattr(database._SUPABASE_HTTP, "get", fake_get)
    monkeypatch.setattr(database._SUPABASE_HTTP, "post", fake_post)

    client = TestClient(main.app)
    me = client.get("/api/profile/me", headers={"Authorization": "Bearer valid"}).json()
    assert me["total_xp"] == 257
    assert me["score"] == 257
    assert 257 in upserted_scores

    lb = client.get("/api/leaderboard?limit=10&offset=0").json()
    assert lb["leaderboard"][0]["total_xp"] == 257
    assert lb["leaderboard"][0]["score"] == 257


def test_leaderboard_tiebreakers_streak_parity_and_dummy_cleanup(tmp_path, monkeypatch):
    _setup_isolated_runtime(tmp_path, monkeypatch)
    client = TestClient(main.app)

    today_ist, yesterday_ist = database.get_ist_today_yesterday()

    uid_real_4_solves = "93939393-1111-4111-8111-939393939393"
    uid_tie_zero_solves = "94949494-1111-4111-8111-949494949494"
    uid_tie_high_streak = "95959595-1111-4111-8111-959595959595"
    uid_tie_low_streak = "96969696-1111-4111-8111-969696969696"

    nil_uid = "00000000-0000-0000-0000-000000000000"
    act_uid = "00000000-0000-0000-0000-000000000002"
    con_uid = "00000000-0000-0000-0000-000000000003"

    conn = database.get_runtime_connection()
    conn.executemany(
        """
        INSERT INTO user_profiles (id, username, streak, max_streak, last_streak_date, score, solves, tier)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'free')
        """,
        [
            # Drifted real user (score=0, streak=0 in user_profiles, but 4 active solves across today/yesterday IST)
            (uid_real_4_solves, "RealSolver", 0, 0, None, 0, 0),
            # Same 500 XP as RealSolver, but 0 solved problems -> must rank BELOW RealSolver
            (uid_tie_zero_solves, "ZeroSolver", 0, 0, None, 500, 0),
            # Secondary tiebreaker: same 200 XP and same 2 solves, streak 3 vs streak 1
            (uid_tie_low_streak, "LowStreakDev", 1, 1, today_ist, 200, 2),
            (uid_tie_high_streak, "HighStreakDev", 3, 3, today_ist, 200, 2),
            # Dummy test records that MUST be purged/hidden from Leaderboard
            (nil_uid, "NilUser", 99, 99, today_ist, 9999, 50),
            (act_uid, "ActivityTester", 5, 5, today_ist, 5000, 20),
            (con_uid, "ConsistencyTester", 5, 5, today_ist, 5000, 20),
        ],
    )
    conn.executemany(
        "INSERT INTO user_solves (user_id, mode, problem_id, best_points, best_grade, solved_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (uid_real_4_solves, "practice", 1, 125, "Surgical", f"{today_ist}T06:00:00Z"),
            (uid_real_4_solves, "practice", 2, 125, "Clean", f"{today_ist}T06:10:00Z"),
            (uid_real_4_solves, "practice", 3, 125, "Clean", f"{yesterday_ist}T06:00:00Z"),
            (uid_real_4_solves, "interview", 1, 125, "Surgical", f"{yesterday_ist}T06:05:00Z"),
            (uid_tie_high_streak, "practice", 1, 100, "Refactor", f"{today_ist}T06:00:00Z"),
            (uid_tie_high_streak, "practice", 2, 100, "Refactor", f"{yesterday_ist}T06:00:00Z"),
            (uid_tie_low_streak, "practice", 1, 100, "Refactor", f"{today_ist}T06:00:00Z"),
            (uid_tie_low_streak, "practice", 2, 100, "Refactor", f"{today_ist}T06:00:00Z"),
        ],
    )
    conn.commit()
    conn.close()

    # Re-run startup backfill & cleanup safely on this DB
    database._RUNTIME_WAL_INITIALIZED_PATHS.clear()
    database.ensure_runtime_db()
    database.invalidate_leaderboard_cache()

    monkeypatch.setattr(
        main,
        "verify_supabase_token",
        lambda tok: {"id": uid_real_4_solves, "username": "RealSolver"},
    )
    headers = {"Authorization": "Bearer valid"}

    me = client.get("/api/profile/me", headers=headers).json()
    assert me["total_xp"] == 500
    assert me["total_solved"] == 4
    assert me["current_streak"] == 2
    assert me["streak"] == 2

    lb = client.get("/api/leaderboard?limit=20&offset=0").json()
    names = [e["username"] for e in lb["leaderboard"]]

    # Dummy test accounts completely absent
    assert "NilUser" not in names
    assert "ActivityTester" not in names
    assert "ConsistencyTester" not in names

    # Exact sort order:
    # 1. RealSolver (500 XP, 4 solved, streak 2)
    # 2. ZeroSolver (500 XP, 0 solved, streak 0)
    # 3. HighStreakDev (200 XP, 2 solved, streak 3)
    # 4. LowStreakDev (200 XP, 2 solved, streak 1)
    assert names == ["RealSolver", "ZeroSolver", "HighStreakDev", "LowStreakDev"]

    top = lb["leaderboard"][0]
    assert top["total_xp"] == me["total_xp"] == 500
    assert top["total_solved"] == me["total_solved"] == 4
    assert top["streak"] == me["current_streak"] == 2

