import json
import os
import sqlite3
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
import prewarm_cache  # noqa: E402
import runner  # noqa: E402
import translator  # noqa: E402


SAMPLE_BUGGY_FINTECH = (
    "def settle_webhooks(lines):\n"
    "    seen = set()\n"
    "    total = 0\n"
    "    applied = []\n"
    "    for raw in lines:\n"
    "        if not raw.strip():\n"
    "            continue\n"
    "        key, amt_str = raw.split(',')\n"
    "        amt = int(amt_str)\n"
    "        if key not in seen or True:\n"
    "            seen.add(key)\n"
    "            total += amt\n"
    "            applied.append(key)\n"
    "    return total\n"
    "\n"
    "n = int(input())\n"
    "rows = [input() for _ in range(n)]\n"
    "print(settle_webhooks(rows))\n"
)

SAMPLE_FIXED_FINTECH = (
    "def settle_webhooks(lines):\n"
    "    seen = set()\n"
    "    total = 0\n"
    "    applied = []\n"
    "    for raw in lines:\n"
    "        if not raw.strip():\n"
    "            continue\n"
    "        key, amt_str = raw.split(',')\n"
    "        amt = int(amt_str)\n"
    "        if key not in seen:\n"
    "            seen.add(key)\n"
    "            total += amt\n"
    "            applied.append(key)\n"
    "    return total\n"
    "\n"
    "n = int(input())\n"
    "rows = [input() for _ in range(n)]\n"
    "print(settle_webhooks(rows))\n"
)

SAMPLE_BUGGY_SAAS = (
    "owner = {'inv1': 'alice', 'inv2': 'bob'}\n"
    "req_user, inv_id = input().strip().split(',')\n"
    "print(owner.get(inv_id, 'none'))\n"
)

SAMPLE_FIXED_SAAS = (
    "owner = {'inv1': 'alice', 'inv2': 'bob'}\n"
    "req_user, inv_id = input().strip().split(',')\n"
    "if owner.get(inv_id) != req_user:\n"
    "    print('forbidden')\n"
    "else:\n"
    "    print(owner.get(inv_id, 'none'))\n"
)


def _create_temp_real_world_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS problems (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT UNIQUE,
            difficulty TEXT,
            category TEXT,
            sector TEXT,
            bug_category TEXT,
            tags TEXT,
            description TEXT,
            buggy_code TEXT,
            fixed_code TEXT,
            hint TEXT,
            root_cause TEXT,
            followup_question TEXT,
            test_cases TEXT,
            language TEXT DEFAULT 'python'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO problems
        (id, title, difficulty, category, sector, bug_category, tags, description,
         buggy_code, fixed_code, hint, root_cause, followup_question, test_cases, language)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            1,
            "Duplicate Webhook Payout Credit",
            "Easy",
            "Fintech",
            "Fintech",
            "Idempotency",
            json.dumps(["payments", "webhooks", "idempotency"]),
            "Webhook retries credit the merchant ledger twice when the same event key arrives again.",
            SAMPLE_BUGGY_FINTECH,
            SAMPLE_FIXED_FINTECH,
            "Track processed idempotency keys before adding the amount.",
            "Missing idempotency check allowed duplicate webhook keys to double-credit total.",
            "How would you persist idempotency keys across multiple webhook workers?",
            json.dumps(
                [
                    {"input": "2\nk1,100\nk2,50\n", "expected_output": "150"},
                    {"input": "3\nk1,100\nk1,100\nk2,25\n", "expected_output": "125"},
                ]
            ),
            "python",
        ),
    )
    conn.execute(
        """
        INSERT INTO problems
        (id, title, difficulty, category, sector, bug_category, tags, description,
         buggy_code, fixed_code, hint, root_cause, followup_question, test_cases, language)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            2,
            "Tenant Invoice BOLA Exposure",
            "Medium",
            "SaaS Security",
            "SaaS Security",
            "IDOR",
            json.dumps(["security", "idor", "authorization"]),
            "Fetching an invoice ignores whether the authenticated requester owns the resource.",
            SAMPLE_BUGGY_SAAS,
            SAMPLE_FIXED_SAAS,
            "Verify owner matches req_user before returning the record.",
            "Missing authorization check let any user read another tenant's invoice.",
            "How do you prevent IDOR across GraphQL or batch API endpoints?",
            json.dumps(
                [
                    {"input": "alice,inv1", "expected_output": "alice"},
                    {"input": "alice,inv2", "expected_output": "forbidden"},
                ]
            ),
            "python",
        ),
    )
    conn.commit()
    conn.close()


def _setup_real_world_env(tmp_path: Path, monkeypatch):
    temp_rw = tmp_path / "real_world_problems.db"
    _create_temp_real_world_db(temp_rw)

    temp_runtime = tmp_path / "runtime_state.db"
    temp_lang_db = tmp_path / "language_variants.db"

    monkeypatch.setattr(database, "REAL_WORLD_DB_PATH", temp_rw)
    monkeypatch.setattr(database, "RUNTIME_DB_PATH", temp_runtime)
    monkeypatch.setattr(database, "_RUNTIME_WAL_INITIALIZED_PATHS", set())
    monkeypatch.setattr(database, "LANGUAGE_VARIANTS_DB_PATH", temp_lang_db)
    monkeypatch.setattr(database, "_LANG_VARIANTS_WAL_INITIALIZED_PATHS", set())
    monkeypatch.setattr(database, "SUPABASE_URL", "")
    monkeypatch.setattr(database, "SUPABASE_KEY", "")
    monkeypatch.setattr(database, "SUPABASE_SERVICE_ROLE_KEY", "")
    database.ensure_runtime_db()
    database.ensure_language_variants_db()

    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()
    with main._RUN_RATE_LOCK:
        main._RUN_RATE_BUCKETS.clear()
    with translator._MEM_CACHE_LOCK:
        translator._MEM_TRANSLATION_CACHE.clear()
    return temp_rw


def test_normalize_mode_and_db_path_aliases():
    assert database.normalize_mode("practice") == "practice"
    assert database.normalize_mode("interview") == "interview"
    assert database.normalize_mode("real_world") == "real_world"
    assert database.normalize_mode("real-world") == "real_world"
    assert database.normalize_mode("Real World") == "real_world"

    assert database.get_problem_db_path("real_world") == database.REAL_WORLD_DB_PATH
    assert database.get_problem_db_path("real-world") == database.REAL_WORLD_DB_PATH

    assert prewarm_cache._parse_modes("real_world") == ["real_world"]
    assert "real_world" in prewarm_cache._parse_modes("all")


def test_real_world_catalog_filtering_and_no_secret_leak(tmp_path, monkeypatch):
    _setup_real_world_env(tmp_path, monkeypatch)
    client = TestClient(main.app)

    r_api = client.get("/api/problems?mode=real_world")
    assert r_api.status_code == 200
    assert r_api.json()["total"] == 2

    r_sector = client.get("/problems?mode=real_world&sector=Fintech")
    assert r_sector.status_code == 200
    fintech_items = r_sector.json()["problems"]
    assert len(fintech_items) == 1
    assert fintech_items[0]["sector"] == "Fintech"
    assert fintech_items[0]["bug_category"] == "Idempotency"

    r_bug = client.get("/api/problems?mode=real_world&bug_category=IDOR")
    assert r_bug.status_code == 200
    assert len(r_bug.json()["problems"]) == 1
    assert r_bug.json()["problems"][0]["sector"] == "SaaS Security"

    detail = client.get("/problems/1?mode=real_world")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["sector"] == "Fintech"
    assert payload["bug_category"] == "Idempotency"
    assert "followup_question" in payload
    assert "fixed_code" not in payload
    assert "root_cause" not in payload

    detail_api = client.get("/api/problems/1?mode=real_world")
    assert detail_api.status_code == 200
    assert "fixed_code" not in detail_api.json()
    assert "root_cause" not in detail_api.json()


def test_real_world_runner_submit_reveals_root_cause_and_tracks_stats(tmp_path, monkeypatch):
    _setup_real_world_env(tmp_path, monkeypatch)
    client = TestClient(main.app)

    uid = "77777777-7777-4777-8777-777777777777"
    monkeypatch.setattr(
        core.auth, "verify_supabase_token",
        lambda tok: {"id": uid, "username": "IncidentResponder"},
    )
    headers = {"Authorization": "Bearer valid"}

    # Buggy starter fails real test suite
    fail_resp = client.post(
        "/submit-patch",
        headers=headers,
        json={
            "problem_id": 1,
            "user_code": SAMPLE_BUGGY_FINTECH,
            "language": "python",
            "mode": "real_world",
        },
    )
    assert fail_resp.status_code == 200
    assert fail_resp.json()["passed"] is False
    assert "root_cause" not in fail_resp.json()

    with main._SUBMIT_RATE_LOCK:
        main._SUBMIT_RATE_BUCKETS.clear()

    # Fixed patch passes and reveals root_cause + updates real_world_solved
    pass_resp = client.post(
        "/api/submit",
        headers=headers,
        json={
            "problem_id": 1,
            "user_code": SAMPLE_FIXED_FINTECH,
            "language": "python",
            "mode": "real_world",
        },
    )
    assert pass_resp.status_code == 200
    pass_data = pass_resp.json()
    assert pass_data["passed"] is True
    assert "idempotency check" in pass_data["root_cause"].lower()
    assert "workers" in pass_data["followup_question"].lower()

    # Second submit is idempotent on XP/solves, and directory marks #1 solved only in real_world
    me = client.get("/api/profile/me", headers=headers).json()
    assert me["real_world_solved"] == 1
    assert me["practice_solved"] == 0
    assert me["interview_solved"] == 0
    assert me["total_solved"] == 1

    lb = client.get("/api/leaderboard").json()
    assert lb["leaderboard"][0]["real_world_solved"] == 1
    assert lb["leaderboard"][0]["practice_solved"] == 0

    rw_list = client.get("/api/problems?mode=real_world&sort=id", headers=headers).json()["problems"]
    assert rw_list[0]["solved"] is True
    assert rw_list[1]["solved"] is False

    # Same ID in Practice remains unsolved
    practice_list = client.get("/api/problems?mode=practice&limit=5&sort=id", headers=headers).json()["problems"]
    p1 = next(item for item in practice_list if item["id"] == 1)
    assert p1["solved"] is False


def test_real_world_translation_cache_is_mode_isolated(tmp_path, monkeypatch):
    _setup_real_world_env(tmp_path, monkeypatch)

    monkeypatch.setattr(translator, "_load_env_key", lambda: "test-key")
    monkeypatch.setattr(
        translator,
        "_call_gemini_api",
        lambda api_key, prompt, temperature=0.15: {
            "code": (
                "package main\nimport \"fmt\"\nfunc main() { fmt.Println(1) }"
                if "Webhook" in prompt
                else "package main\nfunc other() {}"
            )
        },
    )

    rw_code = translator.get_or_translate_problem_code(
        mode="real_world",
        problem_id=1,
        language="go",
        python_buggy_code=SAMPLE_BUGGY_FINTECH,
        title="Duplicate Webhook Payout Credit",
        description="Webhook bug",
        test_cases=[{"input": "a", "expected_output": "b"}],
    )
    assert "package main" in rw_code

    assert translator.get_cached_translation("real_world", 1, "go") is not None
    assert translator.get_cached_translation("practice", 1, "go") is None
    assert translator.get_cached_translation("interview", 1, "go") is None


def test_live_real_world_catalog_if_present():
    rw_path = BACKEND_DIR / "real_world_problems.db"
    if not rw_path.exists():
        return
    conn = sqlite3.connect(rw_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM problems ORDER BY id ASC").fetchall()
    conn.close()
    for row in rows:
        tests = json.loads(row["test_cases"])
        bug_res = runner.evaluate_patch(row["buggy_code"], tests, language="python")
        fix_res = runner.evaluate_patch(row["fixed_code"], tests, language="python")
        assert bug_res["passed"] is False, f"buggy_code passed unexpectedly on #{row['id']}"
        assert fix_res["passed"] is True, f"fixed_code failed on #{row['id']}: {fix_res.get('message')}"


def test_sqlite3_sandbox_allows_memory_only_and_blocks_disk_paths():
    ok_mem, _ = runner._check_python_security("import sqlite3\nc = sqlite3.connect(':memory:')\n")
    assert ok_mem is True

    bad_disk, msg_disk = runner._check_python_security("import sqlite3\nc = sqlite3.connect('problems.db')\n")
    assert bad_disk is False and "Security Alert" in msg_disk

    bad_dyn, msg_dyn = runner._check_python_security("import sqlite3\np = 'x.db'\nc = sqlite3.connect(p)\n")
    assert bad_dyn is False and "Security Alert" in msg_dyn

    bad_attach, msg_attach = runner._check_python_security(
        "import sqlite3\nc = sqlite3.connect(':memory:')\nc.execute(\"ATTACH DATABASE 'problems.db' AS x\")\n"
    )
    assert bad_attach is False and "Security Alert" in msg_attach
