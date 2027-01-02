import os
import sys
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# Ensure relative DB_PATH ("problems.db") resolves inside backend/
os.chdir(BACKEND_DIR)

import main  # noqa: E402
import core.auth  # noqa: E402
import routers.execution  # noqa: E402

client = TestClient(main.app)

EXPECTED_CATEGORIES = {
    "Algorithms",
    "Data Structures",
    "Off-by-One",
    "Edge Cases",
    "Type Coercion",
    "Memory & State",
    "Concurrency",
}


def test_health_root():
    resp = client.get("/")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") == "OK"


def test_categories_all_seven_and_nonzero():
    resp = client.get("/categories")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("total", 0) > 0
    names = {c["name"] for c in data.get("categories", [])}
    assert EXPECTED_CATEGORIES.issubset(names)


def test_problems_list_deduplicated_with_tags_and_test_count():
    resp = client.get("/problems?limit=5000")
    assert resp.status_code == 200
    data = resp.json()
    problems = data.get("problems", [])
    assert len(problems) > 0

    ids = [p["id"] for p in problems]
    assert len(ids) == len(set(ids)), "Duplicate problem IDs returned in /problems"

    sample = problems[0]
    assert "tags" in sample and isinstance(sample["tags"], list)
    assert "test_count" in sample and isinstance(sample["test_count"], int)


def test_problem_detail_strips_hidden_test_cases():
    resp = client.get("/problems/1")
    assert resp.status_code == 200
    data = resp.json()
    assert "test_cases" in data
    assert len(data["test_cases"]) <= 1
    assert data.get("test_count", 0) >= 1


def test_profile_requires_jwt():
    resp = client.get("/profile/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 401


def test_submit_patch_rate_limit_429(monkeypatch):
    # Reset rate bucket for clean deterministic test & stub auth/evaluate_patch
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda token: {"id": "00000000-0000-0000-0000-000000000001", "username": "Tester"},
    )
    async def _stub_fail(**kwargs):
        return {"passed": False, "message": "Stubbed evaluation"}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_fail)

    headers = {"Authorization": "Bearer test-token"}
    payload = {
        "problem_id": 1,
        "user_code": "print('test')",
        "language": "python",
    }

    first = client.post("/submit-patch", json=payload, headers=headers)
    assert first.status_code == 200

    second = client.post("/submit-patch", json=payload, headers=headers)
    assert second.status_code == 429


def test_responses_include_utf8_charset():
    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert "charset=utf-8" in health_resp.headers.get("content-type", "").lower()

    unauth_resp = client.get("/profile/00000000-0000-0000-0000-000000000000")
    assert unauth_resp.status_code == 401
    assert "charset=utf-8" in unauth_resp.headers.get("content-type", "").lower()

    svg_resp = client.get("/badge/unknown_tester_utf8.svg")
    assert svg_resp.status_code == 200
    svg_ct = svg_resp.headers.get("content-type", "").lower()
    assert "image/svg+xml" in svg_ct and "charset=utf-8" in svg_ct


def test_api_users_public_profile_bundle(monkeypatch):
    import database as db

    uid = "00000000-0000-0000-0000-000000000099"
    today_ist, _ = db.get_ist_today_yesterday()

    monkeypatch.setattr(
        db,
        "_lookup_public_user_row",
        lambda ident: {
            "id": uid,
            "username": "Patel Yug",
            "score": 268,
            "streak": 2,
            "solves": 2,
            "tier": "free",
        }
        if ident in (uid, "Patel Yug")
        else None,
    )
    monkeypatch.setattr(db, "_compute_user_global_rank", lambda user_id, user_score: (2, 1420))
    monkeypatch.setattr(
        db,
        "fetch_user_solve_history",
        lambda user_id, access_token=None, limit=2000: [
            {"problem_id": 1, "best_points": 140, "best_grade": "Surgical", "solved_at": f"{today_ist}T10:15:00Z"},
            {"problem_id": 2, "best_points": 128, "best_grade": "Refactor", "solved_at": f"{today_ist}T09:00:00Z"},
        ],
    )

    resp = client.get(f"/api/users/{uid}/public-profile")
    assert resp.status_code == 200
    data = resp.json()

    assert data["profile"]["display_name"] == "Patel Yug"
    assert data["profile"]["initials"] == "PY"
    assert data["profile"]["rank"] == 2
    assert data["profile"]["score"] == 268
    assert data["profile"]["solved_count"] >= 2
    assert data["profile"]["total_problems"] > 0

    assert set(data["breakdown"]["difficulty"].keys()) == {"Very Easy", "Easy", "Medium", "Hard"}
    assert isinstance(data["breakdown"]["categories"], list)
    assert data["activity"]["weeks"] == 12
    assert len(data["activity"]["days"]) == 84
    assert isinstance(data["solve_dates"], list)
    assert len(data["solve_dates"]) == 2
    assert len(data["solved_challenges"]) == 2
    assert {"id", "mode", "title", "category", "difficulty", "solved_at"}.issubset(data["solved_challenges"][0].keys())

    not_found = client.get("/api/users/00000000-0000-0000-0000-000000000404/public-profile")
    assert not_found.status_code == 404


def test_public_profile_composite_modes_solve_dates_and_very_easy(monkeypatch):
    import database as db

    uid = "00000000-0000-0000-0000-000000000088"
    today_ist, yesterday_ist = db.get_ist_today_yesterday()

    expected_titles = {}
    very_easy_pid = None
    for m in ("practice", "interview", "real_world"):
        conn = db.get_catalog_connection(m)
        try:
            row = conn.execute("SELECT title FROM problems WHERE id = 1").fetchone()
            assert row is not None
            expected_titles[m] = str(row[0]).strip()
            if m == "practice":
                ve_row = conn.execute(
                    "SELECT id FROM problems WHERE LOWER(difficulty) = 'very easy' LIMIT 1"
                ).fetchone()
                if ve_row:
                    very_easy_pid = int(ve_row[0])
        finally:
            conn.close()

    assert len(set(expected_titles.values())) == 3

    solve_history = [
        {"problem_id": 1, "mode": "real_world", "best_points": 160, "best_grade": "Surgical", "solved_at": f"{today_ist}T11:00:00Z"},
        {"problem_id": 1, "mode": "interview", "best_points": 150, "best_grade": "Surgical", "solved_at": f"{today_ist}T10:00:00Z"},
        {"problem_id": 1, "mode": "practice", "best_points": 140, "best_grade": "Refactor", "solved_at": f"{yesterday_ist}T09:00:00Z"},
    ]
    if very_easy_pid and very_easy_pid != 1:
        solve_history.append(
            {"problem_id": very_easy_pid, "mode": "practice", "best_points": 110, "best_grade": "Surgical", "solved_at": f"{yesterday_ist}T08:00:00Z"}
        )

    monkeypatch.setattr(
        db,
        "_lookup_public_user_row",
        lambda ident: {
            "id": uid,
            "username": "MultiModeDev",
            "score": 560,
            "streak": 2,
            "solves": len(solve_history),
            "tier": "free",
        }
        if ident in (uid, "MultiModeDev")
        else None,
    )
    monkeypatch.setattr(db, "_compute_user_global_rank", lambda user_id, user_score: (1, 100))
    monkeypatch.setattr(db, "fetch_user_solve_history", lambda user_id, access_token=None, limit=2000: solve_history)

    resp = client.get("/api/profile/MultiModeDev")
    assert resp.status_code == 200
    data = resp.json()

    # 1. solve_dates preserved for Activity Charts on share links
    assert data["solve_dates"] == [r["solved_at"] for r in solve_history]

    # 2. Composite (mode, problem_id) resolves all three id=1 challenges distinctly
    by_mode = {ch["mode"]: ch for ch in data["solved_challenges"] if ch["id"] == 1}
    assert set(by_mode.keys()) == {"practice", "interview", "real_world"}
    for m, expected_title in expected_titles.items():
        assert by_mode[m]["title"] == expected_title

    # 3. Difficulty breakdown covers all 4 tiers including Very Easy
    diff_breakdown = data["breakdown"]["difficulty"]
    assert set(diff_breakdown.keys()) == {"Very Easy", "Easy", "Medium", "Hard"}
    if very_easy_pid:
        assert diff_breakdown["Very Easy"]["solved"] >= 1
        assert diff_breakdown["Very Easy"]["total"] >= 1


def test_problem_payload_strips_python_comments_safely():
    import io
    import tokenize

    sample_with_strings = (
        "def parse_hex(tag):\n"
        "    # Bug: fails to normalize '#fff' hex strings\n"
        "    # Fix: check prefix before stripping\n"
        "    # Fixed: strip('#')\n"
        "    # Hint: try normalize\n"
        "    # Iterate through characters safely\n"
        '    color = "#ff00ff"\n'
        "    return tag.strip('#') if color else ''  # inline spoiler\n"
    )
    cleaned = main._strip_python_comments(sample_with_strings, "python")
    for marker in ("# Bug:", "# Fix:", "# Fixed:", "# Hint:", "# Iterate", "# inline spoiler"):
        assert marker not in cleaned
    assert '"#ff00ff"' in cleaned
    assert "tag.strip('#')" in cleaned
    compile(cleaned, "<string>", "exec")
    for tok in tokenize.generate_tokens(io.StringIO(cleaned).readline):
        assert tok.type != tokenize.COMMENT

    for pid in (1, 4, 6):
        resp = client.get(f"/problems/{pid}")
        assert resp.status_code == 200
        body = resp.json()
        buggy_code = body.get("buggy_code", "")
        assert buggy_code
        compile(buggy_code, "<string>", "exec")
        for tok in tokenize.generate_tokens(io.StringIO(buggy_code).readline):
            assert tok.type != tokenize.COMMENT, f"Problem {pid} leaked comment token: {tok.string}"


def test_validate_minimal_patch_allows_bug_fix_and_rejects_rewrite():
    import runner

    starter = (
        "import sys\n"
        "def solve():\n"
        "    n_str = sys.stdin.read().strip()\n"
        "    if not n_str:\n"
        "        return\n"
        "    n = int(n_str)\n"
        "    current_sum = sum(range(1, n))\n"
        "    print(current_sum)\n"
        "if __name__ == '__main__':\n"
        "    solve()\n"
    )
    minimal_fix = starter.replace("sum(range(1, n))", "sum(range(1, n + 1))")
    ok_res = runner.validate_minimal_patch(starter, minimal_fix)
    assert ok_res["valid"] is True
    assert ok_res["changed_lines"] == 1
    assert ok_res["max_allowed_changes"] >= 3
    assert ok_res["similarity"] >= 0.55

    # Comments and blank lines alone must not evade rewrite rejection
    full_rewrite = (
        "# Totally new solution\n\n"
        "def compute_fast(num):\n"
        "    return num * (num + 1) // 2\n\n"
        "val = int(input().strip())\n"
        "print(compute_fast(val))\n"
    )
    bad_res = runner.validate_minimal_patch(starter, full_rewrite)
    assert bad_res["valid"] is False
    assert bad_res["reason"] == "rewrite_detected"
    assert "Rewrite detected (" in bad_res["message"]
    assert "LeeIQ requires patching the existing buggy code rather than rewriting from scratch." in bad_res["message"]

    # Deleting all starter code must be rejected immediately
    empty_res = runner.validate_minimal_patch(starter, "")
    assert empty_res["valid"] is False
    assert empty_res["reason"] == "rewrite_detected"

    # Syntax error in small patch skips AST check gracefully so normal SyntaxError feedback runs
    typo_patch = starter.replace("sum(range(1, n))", "sum(range(1, n + 1)")
    typo_res = runner.validate_minimal_patch(starter, typo_patch)
    assert typo_res["valid"] is True


def test_submit_patch_rejects_full_rewrite_even_with_correct_output(monkeypatch):
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda token: {"id": "00000000-0000-0000-0000-000000000077", "username": "RewriteTester"},
    )
    eval_called = {"count": 0}

    async def _stub_eval(**kwargs):
        eval_called["count"] += 1
        return {"passed": True, "message": "All Passed"}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_eval)
    monkeypatch.setattr(routers.execution, "record_user_solve", lambda **kwargs: {"score": 999, "points_earned": 100})

    # Complete rewrite producing exact output for problem 1
    rewritten_solution = "n = int(input().strip())\nprint(n * (n + 1) // 2)\n"
    reject_resp = client.post(
        "/submit-patch",
        json={"problem_id": 1, "user_code": rewritten_solution, "language": "python"},
        headers={"Authorization": "Bearer valid-mock-token"},
    )
    assert reject_resp.status_code == 200
    reject_data = reject_resp.json()
    assert reject_data["passed"] is False
    assert reject_data["rejected_reason"] == "rewrite_detected"
    assert "Rewrite detected (" in reject_data["message"]
    assert "profile" not in reject_data
    assert eval_called["count"] == 0

    # Clear bucket and verify legitimate 1-line fix reaches evaluate_patch cleanly
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    prob1 = client.get("/problems/1").json()
    patched_code = prob1["buggy_code"].replace("range(1, n)", "range(1, n + 1)")
    pass_resp = client.post(
        "/submit-patch",
        json={"problem_id": 1, "user_code": patched_code, "language": "python"},
        headers={"Authorization": "Bearer valid-mock-token"},
    )
    assert pass_resp.status_code == 200
    pass_data = pass_resp.json()
    assert pass_data["passed"] is True
    assert eval_called["count"] == 1


def test_practice_and_interview_dual_catalogs(monkeypatch):
    import io
    import tokenize

    # Practice mode: 1,652 distinct problems (including 100 Very Easy) from problems.db
    prac_list = client.get("/problems?mode=practice&limit=5000")
    assert prac_list.status_code == 200
    prac_data = prac_list.json()
    assert prac_data["total"] == 1652
    assert len(prac_data["problems"]) == 1652
    very_easy_prac = [p for p in prac_data["problems"] if p["difficulty"] == "Very Easy"]
    assert len(very_easy_prac) == 100

    # Verify difficulty sort places Very Easy -> Easy -> Medium -> Hard
    sorted_list = client.get("/problems?mode=practice&sort=difficulty&limit=5000")
    assert sorted_list.status_code == 200
    rank_map = {"Very Easy": 0, "Easy": 1, "Medium": 2, "Hard": 3}
    ranks = [rank_map[p["difficulty"]] for p in sorted_list.json()["problems"]]
    assert ranks == sorted(ranks)

    # Interview mode: 750 problems (250 Easy, 250 Medium, 250 Hard) from interview_problems.db
    int_list = client.get("/problems?mode=interview&limit=5000")
    assert int_list.status_code == 200
    int_data = int_list.json()
    assert int_data["total"] == 750
    assert len(int_data["problems"]) == 750

    diff_counts = {"Easy": 0, "Medium": 0, "Hard": 0}
    for p in int_data["problems"]:
        diff_counts[p["difficulty"]] = diff_counts.get(p["difficulty"], 0) + 1
    assert diff_counts == {"Easy": 250, "Medium": 250, "Hard": 250}

    int_cats = client.get("/categories?mode=interview")
    assert int_cats.status_code == 200
    assert int_cats.json()["total"] == 750

    # Problem #1 in Interview mode stays locked anonymously until a timed session starts
    prac_p1 = client.get("/problems/1?mode=practice")
    locked_int = client.get("/problems/1?mode=interview")
    assert prac_p1.status_code == 200
    assert locked_int.status_code == 200
    prac_body = prac_p1.json()
    locked_body = locked_int.json()
    assert locked_body["locked"] is True
    assert locked_body["buggy_code"] == ""
    assert locked_body["test_cases"] == []
    assert locked_body["title"] == "DFS Path Existence"

    # Verify /submit-patch routes to interview_problems.db when mode='interview'
    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda token: {"id": "00000000-0000-0000-0000-000000000088", "username": "InterviewTester"},
    )
    auth_headers = {"Authorization": "Bearer valid-mock-token"}
    sess_res = client.post(
        "/api/sessions/start",
        json={"problem_id": 1, "mode": "interview"},
        headers=auth_headers,
    )
    assert sess_res.status_code == 200
    int_p1 = client.get("/problems/1?mode=interview", headers=auth_headers)
    assert int_p1.status_code == 200
    int_body = int_p1.json()
    assert int_body["locked"] is False
    assert int_body["title"] != prac_body["title"]
    assert int_body["title"] == "DFS Path Existence"

    buggy_code = int_body.get("buggy_code", "")
    assert buggy_code
    compile(buggy_code, "<string>", "exec")
    for tok in tokenize.generate_tokens(io.StringIO(buggy_code).readline):
        assert tok.type != tokenize.COMMENT, f"Interview problem #1 leaked comment: {tok.string}"

    eval_calls = {"count": 0}
    async def _stub_count_pass(**kwargs):
        eval_calls["count"] += 1
        return {"passed": True, "message": "All Passed"}

    monkeypatch.setattr(routers.execution, "evaluate_patch_async", _stub_count_pass)
    monkeypatch.setattr(routers.execution, "record_user_solve", lambda **kwargs: {"score": 100, "points_earned": 100})

    # Submitting Practice #1 code against Interview #1 must be rejected as rewrite_detected
    wrong_catalog = client.post(
        "/submit-patch",
        json={"problem_id": 1, "user_code": prac_body["buggy_code"], "language": "python", "mode": "interview"},
        headers={"Authorization": "Bearer valid-mock-token"},
    )
    assert wrong_catalog.status_code == 200
    assert wrong_catalog.json()["passed"] is False
    assert wrong_catalog.json()["rejected_reason"] == "rewrite_detected"
    assert eval_calls["count"] == 0


def test_validate_minimal_patch_exact_max_budget_allowed_and_over_rejected():
    import runner

    orig_lines = [
        "import sys",
        "def solve():",
        *[f"    v{i} = {i}" for i in range(1, 14)],
        "    print(v1)",
    ]
    assert len(orig_lines) == 16  # ceil(16 * 0.40) = 7
    starter = "\n".join(orig_lines)

    # Change exactly 7 lines (max_allowed = 7) with long lines, CRLF endings, and trailing spaces
    exact_7_lines = list(orig_lines)
    for idx in range(2, 9):
        exact_7_lines[idx] = f"    v{idx - 1} = int(sys.stdin.readline().strip() or '{idx * 1000}') + {idx}   "
    exact_7_patch = "\r\n".join(exact_7_lines) + "\r\n"

    ok_7 = runner.validate_minimal_patch(starter, exact_7_patch, language="python")
    assert ok_7["max_allowed_changes"] == 7
    assert ok_7["changed_lines"] == 7
    assert ok_7["valid"] is True

    # Exceeding budget by 1 line (8/7) must trigger Rewrite detected
    over_8_lines = list(exact_7_lines)
    over_8_lines[9] = "    v8 = 999"
    over_8_patch = "\n".join(over_8_lines)

    bad_8 = runner.validate_minimal_patch(starter, over_8_patch, language="python")
    assert bad_8["max_allowed_changes"] == 7
    assert bad_8["changed_lines"] == 8
    assert bad_8["valid"] is False
    assert bad_8["reason"] == "rewrite_detected"
    assert "Rewrite detected (8 lines changed, max 7 allowed)." in bad_8["message"]


def test_ai_generator_strips_think_blocks_and_rejects_leaked_reasoning(monkeypatch):
    import ai_generator

    raw_with_think = "<think>\nLet's design a bug carefully...\n</think>\n{\"title\": \"Clean\"}"
    assert ai_generator.strip_thinking_text(raw_with_think) == '{"title": "Clean"}'
    assert ai_generator.contains_leaked_reasoning("Actually, let's simplify the problem.") is True
    assert ai_generator.contains_leaked_reasoning("Let's make the bug an off-by-one check.") is True
    assert ai_generator.contains_leaked_reasoning("Compute the sum of array integers from stdin.") is False

    monkeypatch.setattr(ai_generator, "_load_env_key", lambda: "fake-key")
    monkeypatch.setattr(ai_generator, "insert_ai_problem_to_supabase", lambda p: 100555)

    leaked_candidate = {
        "title": "Monologue Leak",
        "description": "Compute sum. Actually, let's make the bug truncate floats.",
        "tags": ["math"],
        "buggy_code": "import sys\nprint(sys.stdin.read())\n",
        "fixed_code": "import sys\nprint(sys.stdin.read().strip())\n",
        "hint": "Check loop bounds.",
        "test_cases": [{"input": "1", "expected_output": "1"}],
    }
    monkeypatch.setattr(ai_generator, "_call_gemini_api", lambda *a, **kw: leaked_candidate)

    result = ai_generator.generate_ai_bug_challenge(category="Algorithms", difficulty="Easy")
    assert result["id"] == 100555
    assert ai_generator.contains_leaked_reasoning(result["description"]) is False
    assert ai_generator.contains_leaked_reasoning(result["hint"]) is False
    assert ai_generator.contains_leaked_reasoning(result["buggy_code"]) is False


def test_profile_me_update_validation_and_email_lock(monkeypatch, tmp_path):
    import database as db

    temp_runtime = tmp_path / "runtime_profile_test.db"
    monkeypatch.setattr(db, "RUNTIME_DB_PATH", temp_runtime)
    monkeypatch.setattr(db, "_RUNTIME_WAL_INITIALIZED_PATHS", set())
    monkeypatch.setattr(db, "has_supabase_service_key", lambda: False)
    monkeypatch.setattr(db, "_supabase_get_profile_rows", lambda *a, **kw: None)

    uid = "00000000-0000-0000-0000-000000000123"
    verified_email = "google.user@gmail.com"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda token: {"id": uid, "username": "Google User", "email": verified_email},
    )
    auth_headers = {"Authorization": "Bearer valid-google-token"}

    # Unauthenticated update is rejected
    unauth = client.put("/api/profile/me", json={"full_name": "Anon"})
    assert unauth.status_code == 401

    # Email tampering is rejected cleanly
    email_tamper = client.put(
        "/api/profile/me",
        json={"full_name": "Ada Lovelace", "email": "evil@hacker.com"},
        headers=auth_headers,
    )
    assert email_tamper.status_code == 400
    assert "cannot be modified" in email_tamper.json()["detail"].lower()

    # Invalid GitHub usernames must be rejected
    for bad_gh in ("-bad--name", "leading-", "trailing-", "a" * 40, "bad_underscore"):
        resp = client.put(
            "/api/profile/me",
            json={"full_name": "Ada Lovelace", "github_username": bad_gh},
            headers=auth_headers,
        )
        assert resp.status_code == 400, f"Expected 400 for GitHub handle {bad_gh!r}"

    # Invalid/dangerous URLs must be rejected
    for bad_url in ("not-a-url", "javascript:alert(1)", "ftp://example.com", "https://no spaces.com"):
        resp = client.put(
            "/api/profile/me",
            json={"full_name": "Ada Lovelace", "portfolio_url": bad_url},
            headers=auth_headers,
        )
        assert resp.status_code == 400, f"Expected 400 for URL {bad_url!r}"

    # Over-length Location (> 80 chars) rejected
    too_long_loc = client.put(
        "/api/profile/me",
        json={"full_name": "Ada Lovelace", "location": "X" * 81},
        headers=auth_headers,
    )
    assert too_long_loc.status_code == 400

    # Valid update with trimmed Location (80 chars), valid GitHub, and https URL succeeds
    valid_loc_80 = "Stanford / CS Dept & Lab " + ("X" * 55)
    assert len(valid_loc_80) == 80
    ok_resp = client.put(
        "/api/profile/me",
        json={
            "full_name": "  Ada Lovelace  ",
            "github_username": "  ada-lovelace  ",
            "location": f"  {valid_loc_80}  ",
            "bio": "  Systems & Compiler Engineer  ",
            "portfolio_url": "  https://linkedin.com/in/ada-lovelace  ",
            "preferred_language": "cpp",
        },
        headers=auth_headers,
    )
    assert ok_resp.status_code == 200
    saved = ok_resp.json()["profile"]
    assert saved["full_name"] == "Ada Lovelace"
    assert saved["email"] == verified_email
    assert saved["github_username"] == "ada-lovelace"
    assert saved["location"] == valid_loc_80
    assert saved["bio"] == "Systems & Compiler Engineer"
    assert saved["portfolio_url"] == "https://linkedin.com/in/ada-lovelace"
    assert saved["preferred_language"] == "cpp"

    # Reload via GET /api/profile/me returns persisted fields without exposing PII email
    me_resp = client.get("/api/profile/me", headers=auth_headers)
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert "email" not in me_data
    assert me_data["github_username"] == "ada-lovelace"
    assert me_data["location"] == valid_loc_80
    assert me_data["portfolio_url"] == "https://linkedin.com/in/ada-lovelace"





