import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.chdir(BACKEND_DIR)

import database  # noqa: E402
import main  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_runtime_and_supabase(tmp_path, monkeypatch):
    """
    Guarantees every test runs against an isolated temp runtime SQLite DB and never reads
    from or writes to live Supabase or backend/runtime_state.db unless explicitly mocked.
    """
    temp_runtime = tmp_path / "test_runtime_state.db"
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

    yield
