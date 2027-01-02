import os
import re
import copy
import json
import time
import uuid
import base64
import atexit
import random
import shutil
import hashlib
import logging
import sqlite3
import threading
import contextlib
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Tuple, Set

import httpx
from problems_data import CURATED_PROBLEMS

logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parent
_RAW_DATA_DIR = os.getenv("DATA_DIR", "").strip()
DATA_DIR = Path(_RAW_DATA_DIR).expanduser() if _RAW_DATA_DIR else _BACKEND_DIR
if _RAW_DATA_DIR:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = _BACKEND_DIR / "problems.db"
INTERVIEW_DB_PATH = _BACKEND_DIR / "interview_problems.db"
REAL_WORLD_DB_PATH = _BACKEND_DIR / "real_world_problems.db"
VALID_MODES = ("practice", "interview", "real_world")
_SEED_LANGUAGE_VARIANTS_DB_PATH = _BACKEND_DIR / "language_variants.db"
LANGUAGE_VARIANTS_DB_PATH = DATA_DIR / "language_variants.db"
RUNTIME_DB_PATH = DATA_DIR / "runtime_state.db"
AI_PROBLEM_ID_THRESHOLD = 100000
_LANG_VARIANTS_INIT_LOCK = threading.Lock()
_LANG_VARIANTS_WAL_INITIALIZED_PATHS: Set[str] = set()
_RUNTIME_INIT_LOCK = threading.Lock()
_RUNTIME_WAL_INITIALIZED_PATHS: Set[str] = set()
_CATALOG_PRAGMA_LOCK = threading.Lock()
_CATALOG_WAL_INITIALIZED_PATHS: Set[str] = set()
_SUPABASE_TRANSLATIONS_DISABLED = False
_SUPABASE_SUBMISSIONS_DISABLED = False
_SUPABASE_SESSIONS_DISABLED = False

INTERVIEW_TIME_LIMITS: Dict[str, int] = {
    "Very Easy": 420,
    "Easy": 600,
    "Medium": 900,
    "Hard": 1200,
}
INTERVIEW_DEFAULT_TIME_LIMIT_SEC = 900
INTERVIEW_GRACE_SECONDS = 10


def is_unranked_ai_entry(mode: Optional[str], problem_id: Any = None) -> bool:
    """Returns True for unranked AI sandbox problems (mode == 'ai' or ID >= 100000)."""
    if str(mode or "").strip().lower() == "ai":
        return True
    if problem_id is not None:
        try:
            if int(problem_id) >= AI_PROBLEM_ID_THRESHOLD:
                return True
        except (TypeError, ValueError):
            pass
    return False


def normalize_mode(mode: Optional[str]) -> str:
    """Canonicalizes catalog mode to 'practice', 'interview', or 'real_world'."""
    norm = str(mode or "").strip().lower()
    if norm == "interview":
        return "interview"
    if norm in ("real_world", "real-world", "real world", "realworld"):
        return "real_world"
    return "practice"


def get_problem_db_path(mode: Optional[str] = None) -> Path:
    """Returns the SQLite catalog Path corresponding to the active mode."""
    norm = normalize_mode(mode)
    if norm == "interview":
        return INTERVIEW_DB_PATH
    if norm == "real_world":
        return REAL_WORLD_DB_PATH
    return DB_PATH

# Strict allow-lists (eliminates PostgREST filter / wildcard injection — Bug #4)
ALLOWED_CATEGORIES: Dict[str, str] = {
    "algorithms": "Algorithms",
    "data structures": "Data Structures",
    "off-by-one": "Off-by-One",
    "edge cases": "Edge Cases",
    "type coercion": "Type Coercion",
    "memory & state": "Memory & State",
    "concurrency": "Concurrency",
    "variables & basic math": "Variables & Basic Math",
    "if / elif / else & conditions": "If / Elif / Else & Conditions",
    "basic loops": "Basic Loops",
    "simple strings": "Simple Strings",
    "simple lists": "Simple Lists",
    "basic functions": "Basic Functions",
    "fintech": "Fintech",
    "fintech & payments": "Fintech",
    "e-commerce": "E-Commerce",
    "e-commerce & retail": "E-Commerce",
    "saas security": "SaaS Security",
    "saas & api security (owasp)": "SaaS Security",
    "logistics": "Logistics",
    "logistics & booking": "Logistics",
    "healthcare": "Healthcare",
    "healthcare & compliance": "Healthcare",
    "cloud & infra": "Cloud & Infra",
    "cloud": "Cloud & Infra",
    "infra": "Cloud & Infra",
}

ALLOWED_SECTORS: Dict[str, str] = {
    "fintech": "Fintech",
    "fintech & payments": "Fintech",
    "e-commerce": "E-Commerce",
    "e-commerce & retail": "E-Commerce",
    "ecommerce": "E-Commerce",
    "saas security": "SaaS Security",
    "saas & api security (owasp)": "SaaS Security",
    "logistics": "Logistics",
    "logistics & booking": "Logistics",
    "healthcare": "Healthcare",
    "healthcare & compliance": "Healthcare",
    "cloud & infra": "Cloud & Infra",
    "cloud": "Cloud & Infra",
    "infra": "Cloud & Infra",
}

_SAFE_FILTER_TEXT_RE = re.compile(r"^[A-Za-z0-9 &/_()-]{1,64}$")

ALLOWED_DIFFICULTIES: Dict[str, str] = {
    "very easy": "Very Easy",
    "easy": "Easy",
    "medium": "Medium",
    "hard": "Hard",
}

DIFFICULTY_ORDER: Dict[str, int] = {
    "Very Easy": 0,
    "Easy": 1,
    "Medium": 2,
    "Hard": 3,
}


def normalize_difficulty_label(raw: Optional[str], default: str = "Medium") -> str:
    """Canonicalizes difficulty strings without mangling multi-word tiers like 'Very Easy'."""
    norm = str(raw or "").strip().lower()
    if norm in ALLOWED_DIFFICULTIES:
        return ALLOWED_DIFFICULTIES[norm]
    fallback = str(default or "Medium").strip().lower()
    return ALLOWED_DIFFICULTIES.get(fallback, "Medium")

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# Short-lived thread-safe LRU cache for Supabase Auth JWT verification (stores SHA-256 hashes only)
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_TOKEN_CACHE_TTL_SEC = 180.0
_TOKEN_CACHE_MAX_SIZE = 10000

# In-memory snapshot cache for static read-only problem catalogs (practice, interview, real_world)
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_SNAPSHOTS: Dict[Tuple[str, str], Dict[str, Any]] = {}

# Bounded TTL cache for leaderboard pages & global ranking reads (invalidated immediately on solve)
_LEADERBOARD_CACHE_LOCK = threading.Lock()
_LEADERBOARD_FETCH_LOCK = threading.Lock()
_LEADERBOARD_CACHE_TTL_SEC = 45.0
_LEADERBOARD_RANKINGS_CACHE: Dict[Tuple[str, bool, str], Tuple[float, List[Dict[str, Any]]]] = {}
_LEADERBOARD_PAGE_CACHE: Dict[Tuple[str, bool, str, str, int, int], Tuple[float, Dict[str, Any]]] = {}

# Bounded per-user submit lock pool preventing concurrent double-submit XP/solve race conditions
_USER_SUBMIT_LOCKS_GUARD = threading.Lock()
_USER_SUBMIT_LOCKS: "OrderedDict[str, List[Any]]" = OrderedDict()
_USER_SUBMIT_LOCK_MAX_ENTRIES = 2048


def _load_env_file() -> None:
    for env_path in (_BACKEND_DIR / ".env", Path(".env")):
        if not env_path.exists():
            continue
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
        except Exception as exc:
            logger.warning("Could not parse .env file %s: %s", env_path, exc)


def _is_production_env() -> bool:
    env = (os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "").strip().lower()
    return env in ("production", "prod")


_load_env_file()

if _is_production_env():
    SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()
else:
    SUPABASE_URL = os.getenv("SUPABASE_URL", "https://rqkymtiatlkrndsqmoys.supabase.co").rstrip("/")
    SUPABASE_KEY = os.getenv("SUPABASE_KEY", "sb_publishable_Re4QdRQd83O7RAAAAJBx4g_jc6l23_P")
SUPABASE_SERVICE_ROLE_KEY = (
    os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    or os.getenv("SUPABASE_SECRET_KEY", "").strip()
)


def validate_production_supabase_env() -> None:
    """Fails fast during startup in production if required Supabase env vars are missing."""
    if not _is_production_env():
        return
    missing = []
    if not os.getenv("SUPABASE_URL", "").strip():
        missing.append("SUPABASE_URL")
    if not os.getenv("SUPABASE_KEY", "").strip():
        missing.append("SUPABASE_KEY")
    if not (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        or os.getenv("SUPABASE_SECRET_KEY", "").strip()
    ):
        missing.append("SUPABASE_SERVICE_ROLE_KEY")
    if missing:
        raise RuntimeError(
            f"Missing required Supabase environment variable(s) in production: {', '.join(missing)}"
        )


# Persistent HTTP keep-alive connection pool for Supabase REST & Auth APIs
_SUPABASE_HTTP = httpx.Client(
    base_url=SUPABASE_URL,
    timeout=httpx.Timeout(connect=3.0, read=5.0, write=4.0, pool=5.0),
    limits=httpx.Limits(max_connections=80, max_keepalive_connections=40, keepalive_expiry=30.0),
)
atexit.register(_SUPABASE_HTTP.close)


def has_supabase_service_key() -> bool:
    return bool(SUPABASE_SERVICE_ROLE_KEY)


def is_valid_user_id(user_id: Optional[str]) -> bool:
    """Strictly validates Supabase Auth UUIDs to prevent PostgREST filter tampering."""
    if not user_id or not isinstance(user_id, str):
        return False
    return bool(_UUID_RE.match(user_id.strip()))


def validate_category_filter(category: Optional[str]) -> Optional[str]:
    """Returns canonical category name, None for 'All', or raises ValueError on invalid input."""
    if not category:
        return None
    norm = category.strip().lower()
    if norm in ("", "all", "all tracks"):
        return None
    canonical = ALLOWED_CATEGORIES.get(norm)
    if canonical is None:
        raise ValueError("Invalid category filter.")
    return canonical


def validate_difficulty_filter(difficulty: Optional[str]) -> Optional[str]:
    """Returns canonical difficulty name, None for 'All', or raises ValueError on invalid input."""
    if not difficulty:
        return None
    norm = difficulty.strip().lower()
    if norm in ("", "all", "all levels"):
        return None
    canonical = ALLOWED_DIFFICULTIES.get(norm)
    if canonical is None:
        raise ValueError("Invalid difficulty filter.")
    return canonical


def validate_sector_filter(sector: Optional[str]) -> Optional[str]:
    """Returns canonical Real-World sector name, None for 'All', or raises ValueError on invalid input."""
    if not sector:
        return None
    cleaned = sector.strip()
    norm = cleaned.lower()
    if norm in ("", "all", "all sectors"):
        return None
    canonical = ALLOWED_SECTORS.get(norm)
    if canonical is None:
        raise ValueError("Invalid sector filter.")
    return canonical


def validate_bug_category_filter(bug_category: Optional[str]) -> Optional[str]:
    """Returns safe Real-World bug_category string, None for 'All', or raises ValueError on invalid characters."""
    if not bug_category:
        return None
    cleaned = bug_category.strip()
    norm = cleaned.lower()
    if norm in ("", "all", "all bug types"):
        return None
    if not _SAFE_FILTER_TEXT_RE.match(cleaned):
        raise ValueError("Invalid bug_category filter.")
    return cleaned


def _sanitize_username(raw_name: Optional[str]) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", str(raw_name or "")).strip()
    return (cleaned[:40] or "Engineer")


def _extract_jwt_exp(token: str) -> Optional[float]:
    """Reads JWT exp claim only to fail fast on expired tokens and cap cache TTL."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload_b64 = parts[1]
        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8"))
        exp = payload.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


class SupabaseAuthUnavailableError(RuntimeError):
    """Raised when Supabase Auth cannot be reached due to network timeout or 5xx outage."""


def verify_supabase_token(access_token: Optional[str]) -> Optional[Dict[str, Any]]:
    """
    Cryptographically verifies a user's Supabase JWT via Supabase Auth (/auth/v1/user)
    with a 60-second bounded in-memory cache. Returns verified user dict, None for invalid/expired
    tokens, or raises SupabaseAuthUnavailableError on upstream network timeout / 5xx outage.
    """
    if not access_token or not isinstance(access_token, str):
        return None
    token = access_token.strip()
    if len(token) < 20 or len(token) > 4096:
        return None

    now = time.time()
    jwt_exp = _extract_jwt_exp(token)
    if jwt_exp is not None and jwt_exp <= now:
        return None

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _TOKEN_CACHE_LOCK:
        cached = _TOKEN_CACHE.get(token_hash)
        if cached:
            if now < cached[0]:
                _TOKEN_CACHE.move_to_end(token_hash)
                return dict(cached[1])
            _TOKEN_CACHE.pop(token_hash, None)

    try:
        resp = _SUPABASE_HTTP.get(
            "/auth/v1/user",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        if resp.status_code >= 500:
            logger.warning("Supabase /auth/v1/user returned HTTP %s", resp.status_code)
            raise SupabaseAuthUnavailableError(
                f"Authentication service returned HTTP {resp.status_code}."
            )
        if resp.status_code != 200:
            if resp.status_code not in (401, 403):
                logger.warning("Supabase /auth/v1/user returned HTTP %s", resp.status_code)
            return None

        data = resp.json()
        uid = str(data.get("id") or "").strip()
        if not is_valid_user_id(uid):
            return None

        meta = data.get("user_metadata") or {}
        email = str(data.get("email") or "").strip()
        fallback_name = email.split("@")[0] if "@" in email else "Engineer"
        display_name = _sanitize_username(
            meta.get("full_name") or meta.get("user_name") or fallback_name
        )

        verified_user = {
            "id": uid,
            "username": display_name,
            "email": email,
        }

        cache_until = now + _TOKEN_CACHE_TTL_SEC
        if jwt_exp is not None:
            cache_until = min(cache_until, jwt_exp)

        if cache_until > now:
            with _TOKEN_CACHE_LOCK:
                if token_hash in _TOKEN_CACHE:
                    _TOKEN_CACHE.move_to_end(token_hash)
                else:
                    expired_keys = [k for k, (exp_ts, _) in _TOKEN_CACHE.items() if exp_ts <= now]
                    for k in expired_keys:
                        _TOKEN_CACHE.pop(k, None)
                    while len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX_SIZE:
                        _TOKEN_CACHE.popitem(last=False)
                _TOKEN_CACHE[token_hash] = (cache_until, verified_user)

        return dict(verified_user)
    except SupabaseAuthUnavailableError:
        raise
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        logger.warning("Supabase token verification network failure (%s): %s", type(exc).__name__, exc)
        raise SupabaseAuthUnavailableError("Authentication service temporarily unreachable.") from exc
    except Exception as exc:
        logger.warning("Supabase token verification error: %s", exc)
        return None


def get_connection() -> sqlite3.Connection:
    return get_runtime_connection()


def get_runtime_connection() -> sqlite3.Connection:
    """Opens runtime_state.db with WAL mode and initialized user/session/submission tables."""
    db_path = Path(RUNTIME_DB_PATH)
    resolved_key = str(db_path.resolve())
    if resolved_key not in _RUNTIME_WAL_INITIALIZED_PATHS:
        ensure_runtime_db()
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-16000;")
    except Exception:
        conn.close()
        raise
    return conn


def ensure_runtime_db() -> None:
    """Initializes runtime_state.db tables safely without modifying read-only catalog DBs."""
    db_path = Path(RUNTIME_DB_PATH)
    resolved_key = str(db_path.resolve())
    with _RUNTIME_INIT_LOCK:
        if resolved_key in _RUNTIME_WAL_INITIALIZED_PATHS:
            return
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-16000;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_profiles (
                    id TEXT PRIMARY KEY,
                    full_name TEXT NOT NULL DEFAULT '',
                    username TEXT,
                    streak INTEGER DEFAULT 0,
                    max_streak INTEGER DEFAULT 0,
                    last_streak_date TEXT,
                    score INTEGER DEFAULT 0,
                    solves INTEGER DEFAULT 0,
                    tier TEXT DEFAULT 'free',
                    github_username TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    bio TEXT NOT NULL DEFAULT '',
                    portfolio_url TEXT NOT NULL DEFAULT '',
                    preferred_language TEXT NOT NULL DEFAULT 'python',
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            prof_info = conn.execute("PRAGMA table_info(user_profiles)").fetchall()
            prof_cols = {r[1] for r in prof_info}
            for col_name, col_ddl in (
                ("full_name", "TEXT NOT NULL DEFAULT ''"),
                ("github_username", "TEXT NOT NULL DEFAULT ''"),
                ("location", "TEXT NOT NULL DEFAULT ''"),
                ("bio", "TEXT NOT NULL DEFAULT ''"),
                ("portfolio_url", "TEXT NOT NULL DEFAULT ''"),
                ("preferred_language", "TEXT NOT NULL DEFAULT 'python'"),
            ):
                if col_name not in prof_cols:
                    conn.execute(f"ALTER TABLE user_profiles ADD COLUMN {col_name} {col_ddl}")
            username_is_notnull = any(r[1] == "username" and int(r[3] or 0) == 1 for r in prof_info)
            if username_is_notnull:
                conn.execute("DROP TABLE IF EXISTS user_profiles_v2")
                conn.execute("""
                    CREATE TABLE user_profiles_v2 (
                        id TEXT PRIMARY KEY,
                        full_name TEXT NOT NULL DEFAULT '',
                        username TEXT,
                        streak INTEGER DEFAULT 0,
                        max_streak INTEGER DEFAULT 0,
                        last_streak_date TEXT,
                        score INTEGER DEFAULT 0,
                        solves INTEGER DEFAULT 0,
                        tier TEXT DEFAULT 'free',
                        github_username TEXT NOT NULL DEFAULT '',
                        location TEXT NOT NULL DEFAULT '',
                        bio TEXT NOT NULL DEFAULT '',
                        portfolio_url TEXT NOT NULL DEFAULT '',
                        preferred_language TEXT NOT NULL DEFAULT 'python',
                        last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("""
                    INSERT INTO user_profiles_v2 (
                        id, full_name, username, streak, max_streak, last_streak_date,
                        score, solves, tier, github_username, location, bio,
                        portfolio_url, preferred_language, last_active
                    )
                    SELECT
                        id,
                        CASE
                            WHEN COALESCE(TRIM(full_name), '') != '' THEN full_name
                            ELSE COALESCE(NULLIF(TRIM(username), ''), 'Engineer')
                        END,
                        username,
                        streak,
                        max_streak,
                        last_streak_date,
                        score,
                        solves,
                        tier,
                        github_username,
                        location,
                        bio,
                        portfolio_url,
                        preferred_language,
                        last_active
                    FROM user_profiles
                """)
                conn.execute("DROP TABLE user_profiles")
                conn.execute("ALTER TABLE user_profiles_v2 RENAME TO user_profiles")
            # Backfill legacy full_name from username where blank and enforce unique lowercase handles
            conn.execute("""
                UPDATE user_profiles
                SET full_name = COALESCE(NULLIF(TRIM(username), ''), 'Engineer')
                WHERE COALESCE(TRIM(full_name), '') = ''
            """)
            existing_handles = conn.execute(
                """
                SELECT id, username
                FROM user_profiles
                WHERE username IS NOT NULL
                ORDER BY COALESCE(score, 0) DESC, last_active ASC, id ASC
                """
            ).fetchall()
            seen_handles_lower: Set[str] = set()
            for row_uid, row_uname in existing_handles:
                trimmed = str(row_uname or "").strip()
                valid_handle = (
                    bool(_USERNAME_HANDLE_RE.fullmatch(trimmed))
                    and trimmed.lower() != "engineer"
                )
                if not valid_handle or trimmed.lower() in seen_handles_lower:
                    conn.execute("UPDATE user_profiles SET username = NULL WHERE id = ?", (row_uid,))
                else:
                    seen_handles_lower.add(trimmed.lower())
                    if trimmed != row_uname:
                        conn.execute("UPDATE user_profiles SET username = ? WHERE id = ?", (trimmed, row_uid))
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_user_profiles_username_lower
                ON user_profiles (LOWER(username))
                WHERE username IS NOT NULL
                """
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_solves (
                    user_id TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'practice',
                    problem_id INTEGER NOT NULL,
                    best_points INTEGER DEFAULT 0,
                    best_grade TEXT DEFAULT 'Refactor',
                    solved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, mode, problem_id)
                )
            """)
            # Migrate legacy user_solves without mode column if present
            solve_cols = {r[1] for r in conn.execute("PRAGMA table_info(user_solves)").fetchall()}
            if "mode" not in solve_cols:
                conn.execute("ALTER TABLE user_solves ADD COLUMN mode TEXT NOT NULL DEFAULT 'practice'")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_runtime_user_solves_mode ON user_solves (user_id, mode, problem_id)"
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_submissions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'practice',
                    problem_id INTEGER NOT NULL,
                    problem_title TEXT NOT NULL DEFAULT '',
                    difficulty TEXT NOT NULL DEFAULT 'Medium',
                    language TEXT NOT NULL DEFAULT 'python',
                    status TEXT NOT NULL,
                    elapsed_seconds INTEGER NOT NULL DEFAULT 0,
                    xp_awarded INTEGER NOT NULL DEFAULT 0,
                    patch_grade TEXT,
                    session_id TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runtime_submissions_user_ts ON user_submissions (user_id, created_at DESC)"
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS interview_sessions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'interview',
                    problem_id INTEGER NOT NULL,
                    started_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    submitted_at TEXT,
                    elapsed_seconds INTEGER,
                    status TEXT NOT NULL DEFAULT 'active'
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runtime_sessions_lookup ON interview_sessions (user_id, mode, problem_id, status)"
            )
            for tbl, col in (
                ("user_profiles", "id"),
                ("user_solves", "user_id"),
                ("user_submissions", "user_id"),
            ):
                conn.execute(
                    f"""
                    DELETE FROM {tbl}
                    WHERE {col} LIKE 'mock\\_%' ESCAPE '\\'
                       OR {col} LIKE 'test\\_%' ESCAPE '\\'
                       OR {col} LIKE '00000000-0000-0000-0000-%'
                    """
                )
            conn.execute(
                """
                DELETE FROM user_profiles
                WHERE LOWER(TRIM(COALESCE(username, ''))) IN ('activitytester', 'consistencytester')
                """
            )
            # Backfill/reconcile local SQLite user_profiles score/solves/last_streak_date from solves/submissions
            conn.execute("""
                UPDATE user_profiles
                SET
                    score = MAX(
                        COALESCE(score, 0),
                        COALESCE((
                            SELECT SUM(pair_xp) FROM (
                                SELECT MAX(COALESCE(best_points, 0)) AS pair_xp
                                FROM (
                                    SELECT COALESCE(mode, 'practice') AS m, problem_id, best_points
                                    FROM user_solves
                                    WHERE user_solves.user_id = user_profiles.id
                                    UNION ALL
                                    SELECT COALESCE(mode, 'practice') AS m, problem_id, xp_awarded AS best_points
                                    FROM user_submissions
                                    WHERE user_submissions.user_id = user_profiles.id
                                      AND status = 'passed'
                                      AND COALESCE(xp_awarded, 0) > 0
                                )
                                GROUP BY m, problem_id
                            )
                        ), 0)
                    ),
                    solves = MAX(
                        COALESCE(solves, 0),
                        COALESCE((
                            SELECT COUNT(*) FROM (
                                SELECT DISTINCT COALESCE(mode, 'practice') AS m, problem_id
                                FROM user_solves
                                WHERE user_solves.user_id = user_profiles.id
                            )
                        ), 0)
                    ),
                    last_streak_date = COALESCE(
                        last_streak_date,
                        (
                            SELECT SUBSTR(MAX(solved_at), 1, 10)
                            FROM user_solves
                            WHERE user_solves.user_id = user_profiles.id
                        )
                    )
            """)
            # Reconcile active IST streak & max_streak for any existing local SQLite rows where streak lagged
            local_profiles = conn.execute(
                "SELECT id, username, streak, max_streak, last_streak_date, score, solves, tier FROM user_profiles"
            ).fetchall()
            for row in local_profiles:
                uid_val = str(row[0])
                solve_ts_rows = conn.execute(
                    "SELECT solved_at FROM user_solves WHERE user_id = ? ORDER BY solved_at DESC LIMIT 500",
                    (uid_val,),
                ).fetchall()
                if not solve_ts_rows:
                    continue
                ist_summary = compute_ist_streak_summary(
                    [{"solved_at": _normalize_iso_utc(ts[0])} for ts in solve_ts_rows]
                )
                eff_st = max(
                    get_effective_streak(int(row[2] or 0), row[4]) if row[4] is not None else 0,
                    int(ist_summary.get("current_streak") or 0),
                )
                max_st = max(int(row[3] or 0), int(ist_summary.get("max_streak") or 0), eff_st)
                last_dt = row[4] or ist_summary.get("last_streak_date")
                if ist_summary.get("last_streak_date"):
                    last_dt = max(str(last_dt or ""), str(ist_summary["last_streak_date"]))
                if eff_st != int(row[2] or 0) or max_st != int(row[3] or 0) or last_dt != row[4]:
                    conn.execute(
                        "UPDATE user_profiles SET streak = ?, max_streak = ?, last_streak_date = ? WHERE id = ?",
                        (eff_st, max_st, last_dt, uid_val),
                    )
            conn.commit()
            _RUNTIME_WAL_INITIALIZED_PATHS.add(resolved_key)
        finally:
            conn.close()


def _apply_catalog_wal_if_writable(db_path: Path) -> None:
    """Enables WAL mode and concurrency PRAGMAs on a catalog DB when it is writable.

    In locked-down production containers where catalog DBs are mounted/chmodded read-only
    (e.g., 444 root:root), WAL mode cannot be toggled at runtime and is skipped cleanly.
    """
    resolved_key = str(db_path.resolve())
    if resolved_key in _CATALOG_WAL_INITIALIZED_PATHS or not db_path.exists():
        return
    with _CATALOG_PRAGMA_LOCK:
        if resolved_key in _CATALOG_WAL_INITIALIZED_PATHS:
            return
        if not (os.access(db_path, os.W_OK) and os.access(db_path.parent, os.W_OK)):
            _CATALOG_WAL_INITIALIZED_PATHS.add(resolved_key)
            return
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(db_path, timeout=5.0)
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-16000;")
        except sqlite3.OperationalError as exc:
            logger.info("Skipping WAL pragma on read-only catalog %s: %s", db_path.name, exc)
        finally:
            if conn is not None:
                conn.close()
            _CATALOG_WAL_INITIALIZED_PATHS.add(resolved_key)


def ensure_catalog_concurrency_pragmas() -> None:
    """Configures WAL, busy_timeout, synchronous=NORMAL, and 16 MB cache on catalog DBs at startup."""
    for catalog_mode in VALID_MODES:
        _apply_catalog_wal_if_writable(get_problem_db_path(catalog_mode))


def get_catalog_connection(mode: Optional[str] = None) -> sqlite3.Connection:
    """Opens the selected problem catalog SQLite database strictly read-only with tuned PRAGMAs."""
    db_path = get_problem_db_path(mode)
    if not db_path.exists():
        raise FileNotFoundError(f"Catalog database not found: {db_path}")
    _apply_catalog_wal_if_writable(db_path)
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-16000;")
    except Exception:
        conn.close()
        raise
    return conn


def _supabase_headers(
    access_token: Optional[str] = None,
    prefer: Optional[str] = None,
    use_service_role: bool = False,
) -> Dict[str, str]:
    api_key = SUPABASE_SERVICE_ROLE_KEY if (use_service_role and SUPABASE_SERVICE_ROLE_KEY) else SUPABASE_KEY
    headers = {
        "apikey": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if use_service_role and SUPABASE_SERVICE_ROLE_KEY:
        # New sb_secret_... keys are authenticated via apikey only; legacy eyJ... JWTs also use Bearer.
        if SUPABASE_SERVICE_ROLE_KEY.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {SUPABASE_SERVICE_ROLE_KEY}"
    elif access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    elif api_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {api_key}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


def init_db() -> None:
    """Initializes runtime SQLite state strictly outside read-only catalog databases."""
    ensure_runtime_db()


# ---------------------------------------------------------------------------
# Shared Supabase AI Bug Pool (IDs >= 100001)
# ---------------------------------------------------------------------------

def _normalize_supabase_problem(row: Dict[str, Any]) -> Dict[str, Any]:
    raw_tags = row.get("tags")
    if isinstance(raw_tags, str):
        try:
            raw_tags = json.loads(raw_tags)
        except Exception:
            raw_tags = []
    raw_tests = row.get("test_cases")
    if isinstance(raw_tests, str):
        try:
            raw_tests = json.loads(raw_tests)
        except Exception:
            raw_tests = []

    return {
        "id": int(row["id"]),
        "title": row.get("title", "AI Bug Challenge"),
        "description": row.get("description", ""),
        "difficulty": row.get("difficulty", "Medium"),
        "category": row.get("category", "Algorithms"),
        "tags": raw_tags if isinstance(raw_tags, list) else [],
        "language": row.get("language") or "python",
        "buggy_code": row.get("buggy_code", ""),
        "test_cases": raw_tests if isinstance(raw_tests, list) else [],
        "hint": row.get("hint", "Inspect loop boundaries and edge conditions."),
    }


_AI_WILDCARD_TOKENS = frozenset({"", "all", "any", "random"})

_AI_LANG_ALIASES: Dict[str, str] = {
    "python": "python",
    "python3": "python",
    "python 3": "python",
    "python 3.11": "python",
    "py": "python",
    "py3": "python",
    "javascript": "javascript",
    "js": "javascript",
    "node": "javascript",
    "nodejs": "javascript",
    "typescript": "typescript",
    "ts": "typescript",
    "java": "java",
    "java21": "java",
    "java 21": "java",
    "cpp": "cpp",
    "c++": "cpp",
    "c++20": "cpp",
    "c++17": "cpp",
    "go": "go",
    "golang": "go",
    "go 1.22": "go",
}


def normalize_ai_wildcard(raw: Optional[str]) -> Optional[str]:
    """Treats None, empty string, 'all', 'any', or 'random' as wildcard None."""
    cleaned = str(raw or "").strip()
    if cleaned.lower() in _AI_WILDCARD_TOKENS:
        return None
    return cleaned


def normalize_ai_language(raw: Optional[str], default: Optional[str] = None) -> Optional[str]:
    """Canonicalizes language aliases consistently across AI pool writes and reads."""
    cleaned = normalize_ai_wildcard(raw)
    if cleaned is None:
        return default
    low = cleaned.lower()
    if low in _AI_LANG_ALIASES:
        return _AI_LANG_ALIASES[low]
    for prefix, canonical in (
        ("python", "python"),
        ("javascript", "javascript"),
        ("typescript", "typescript"),
        ("java", "java"),
        ("c++", "cpp"),
        ("cpp", "cpp"),
        ("golang", "go"),
        ("go ", "go"),
    ):
        if low.startswith(prefix):
            return canonical
    return low


def _short_uid(user_id: Optional[str]) -> str:
    s = str(user_id or "").strip()
    return s[:8] if len(s) >= 8 else (s or "guest")


def insert_ai_problem_to_supabase(problem: Dict[str, Any]) -> Optional[int]:
    """Inserts a verified AI bug into Supabase ai_problems (returns permanent ID >= 100001)."""
    if not SUPABASE_SERVICE_ROLE_KEY:
        logger.warning(
            "[AI_POOL] SAVE_FAILED missing SUPABASE_SERVICE_ROLE_KEY; problem '%s' will not persist in shared pool",
            problem.get("title", "unknown"),
        )
        return None
    try:
        cat = validate_category_filter(normalize_ai_wildcard(problem.get("category"))) or "Algorithms"
        diff = validate_difficulty_filter(normalize_ai_wildcard(problem.get("difficulty"))) or "Medium"
        lang = normalize_ai_language(problem.get("language"), default="python") or "python"
        payload = {
            "title": problem["title"],
            "description": problem["description"],
            "difficulty": diff,
            "category": cat,
            "tags": problem.get("tags", []),
            "language": lang,
            "buggy_code": problem["buggy_code"],
            "test_cases": problem.get("test_cases", []),
            "hint": problem.get("hint", "Inspect edge cases and loop bounds."),
        }
        resp = _SUPABASE_HTTP.post(
            "/rest/v1/ai_problems",
            json=payload,
            headers=_supabase_headers(prefer="return=representation", use_service_role=True),
        )
        if 200 <= resp.status_code < 300:
            rows = resp.json()
            if isinstance(rows, list) and rows and "id" in rows[0]:
                new_id = int(rows[0]["id"])
                logger.info(
                    "[AI_POOL] SAVED problem_id=%s to Supabase ai_problems filters=(%s, %s, %s)",
                    new_id,
                    cat,
                    diff,
                    lang,
                )
                return new_id
            logger.warning("[AI_POOL] SAVE_FAILED empty response body on HTTP %s", resp.status_code)
        else:
            logger.warning(
                "[AI_POOL] SAVE_FAILED Supabase ai_problems insert HTTP %s: %s",
                resp.status_code,
                (resp.text or "")[:200],
            )
    except Exception as exc:
        logger.warning("[AI_POOL] SAVE_FAILED Supabase ai_problems insert error: %s", exc)
    return None


_AI_TABLE_MISSING_WARNED = False


def _warn_missing_ai_table_once(status_code: int) -> None:
    global _AI_TABLE_MISSING_WARNED
    if status_code == 404 and not _AI_TABLE_MISSING_WARNED:
        _AI_TABLE_MISSING_WARNED = True
        logger.warning(
            "Supabase 'ai_problems' table returned 404 Not Found; falling back to local SQLite catalog. "
            "Run backend/supabase_rls_hardening.sql in Supabase SQL Editor to create it."
        )


def _fetch_seen_ai_problem_ids(
    user_id: Optional[str],
    access_token: Optional[str] = None,
) -> Set[int]:
    if not is_valid_user_id(user_id):
        return set()
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/user_seen_ai_problems",
            params={"user_id": f"eq.{user_id}", "select": "problem_id", "limit": "2000"},
            headers=_supabase_headers(
                access_token=access_token,
                use_service_role=not bool(access_token),
            ),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list):
                return {int(r["problem_id"]) for r in rows if r.get("problem_id") is not None}
    except Exception as exc:
        logger.warning("Could not fetch user_seen_ai_problems: %s", exc)
    return set()


def mark_ai_problem_seen(
    user_id: Optional[str],
    problem_id: int,
    access_token: Optional[str] = None,
) -> None:
    """Marks an AI problem ID as seen for a verified signed-in user in Supabase."""
    if not is_valid_user_id(user_id) or int(problem_id) < AI_PROBLEM_ID_THRESHOLD:
        return
    try:
        _SUPABASE_HTTP.post(
            "/rest/v1/user_seen_ai_problems",
            params={"on_conflict": "user_id,problem_id"},
            json={
                "user_id": user_id,
                "problem_id": int(problem_id),
                "seen_at": datetime.now(timezone.utc).isoformat(),
            },
            headers=_supabase_headers(
                access_token=access_token,
                prefer="resolution=merge-duplicates,return=minimal",
                use_service_role=not bool(access_token),
            ),
        )
    except Exception as exc:
        logger.warning("Could not mark AI problem %s seen: %s", problem_id, exc)


def fetch_unseen_ai_problem(
    user_id: Optional[str] = None,
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    exclude_ids: Optional[Set[int]] = None,
    access_token: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Fetches 1 unseen AI problem from the shared Supabase pool using strictly
    allow-listed exact equality filters (no ilike wildcards).
    Returns (problem_dict_or_None, remaining_unseen_count).
    """
    safe_cat = validate_category_filter(category)
    safe_diff = validate_difficulty_filter(difficulty)

    seen_ids: Set[int] = set(exclude_ids or set())
    if is_valid_user_id(user_id):
        seen_ids |= _fetch_seen_ai_problem_ids(user_id, access_token=access_token)

    try:
        params: Dict[str, str] = {
            "select": "id,title,description,difficulty,category,tags,language,buggy_code,test_cases,hint",
            "order": "id.desc",
            "limit": "80",
        }
        if safe_cat:
            params["category"] = f"eq.{safe_cat}"
        if safe_diff:
            params["difficulty"] = f"eq.{safe_diff}"

        resp = _SUPABASE_HTTP.get(
            "/rest/v1/ai_problems",
            params=params,
            headers=_supabase_headers(use_service_role=has_supabase_service_key()),
        )
        if resp.status_code == 404:
            _warn_missing_ai_table_once(404)
            return None, 0
        if resp.status_code != 200:
            logger.warning("Supabase ai_problems query returned HTTP %s", resp.status_code)
            return None, 0

        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            return None, 0

        unseen = [
            r for r in rows
            if int(r["id"]) not in seen_ids
            and (not safe_cat or str(r.get("category") or "").strip().lower() == safe_cat.lower())
        ]
        if not unseen:
            return None, 0

        chosen = random.choice(unseen[:15])
        problem = _normalize_supabase_problem(chosen)
        return problem, max(0, len(unseen) - 1)
    except Exception as exc:
        logger.warning("Supabase fetch_unseen_ai_problem failed: %s", exc)
        return None, 0


def claim_next_unseen_ai_problem_rpc(
    user_id: str,
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    language: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Atomically claims the next unseen AI problem for a signed-in user via the Supabase RPC
    public.get_next_unseen_ai_problem (per-user advisory lock + B-tree anti-join, NO RANDOM()).
    Returns (problem_dict_or_None, rpc_available).
    """
    if not is_valid_user_id(user_id):
        return None, False
    if not has_supabase_service_key():
        logger.warning(
            "[AI_POOL] RPC_ERROR missing SUPABASE_SERVICE_ROLE_KEY; cannot claim from shared pool for user=%s",
            _short_uid(user_id),
        )
        return None, False

    safe_cat = validate_category_filter(normalize_ai_wildcard(category))
    safe_diff = validate_difficulty_filter(normalize_ai_wildcard(difficulty))
    safe_lang = normalize_ai_language(language)

    try:
        resp = _SUPABASE_HTTP.post(
            "/rest/v1/rpc/get_next_unseen_ai_problem",
            json={
                "p_user_id": user_id,
                "p_category": safe_cat,
                "p_difficulty": safe_diff,
                "p_language": safe_lang,
            },
            headers=_supabase_headers(use_service_role=True),
        )
        if resp.status_code == 404:
            logger.warning(
                "[AI_POOL] RPC_ERROR get_next_unseen_ai_problem returned 404 (run supabase_ai_pool_rpc.sql in Supabase SQL Editor): %s",
                (resp.text or "")[:180],
            )
            return None, False
        if resp.status_code != 200:
            logger.warning(
                "[AI_POOL] RPC_ERROR get_next_unseen_ai_problem HTTP %s: %s",
                resp.status_code,
                (resp.text or "")[:200],
            )
            return None, False
        rows = resp.json()
        if isinstance(rows, list) and rows:
            claimed = _normalize_supabase_problem(rows[0])
            logger.info(
                "[AI_POOL] HIT user=%s problem_id=%s filters=(%s, %s, %s)",
                _short_uid(user_id),
                claimed["id"],
                safe_cat or "*",
                safe_diff or "*",
                safe_lang or "*",
            )
            return claimed, True
        if isinstance(rows, list):
            logger.info(
                "[AI_POOL] MISS user=%s filters=(%s, %s, %s) -> calling LLM",
                _short_uid(user_id),
                safe_cat or "*",
                safe_diff or "*",
                safe_lang or "*",
            )
            return None, True
        logger.warning("[AI_POOL] RPC_ERROR unexpected JSON payload type=%s", type(rows).__name__)
        return None, False
    except Exception as exc:
        logger.warning("[AI_POOL] RPC_ERROR get_next_unseen_ai_problem exception: %s", exc)
        return None, False


def claim_next_unseen_ai_problem(
    user_id: str,
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    language: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Convenience wrapper returning the claimed AI problem dict or None."""
    prob, _ = claim_next_unseen_ai_problem_rpc(
        user_id=user_id,
        category=category,
        difficulty=difficulty,
        language=language,
    )
    return prob


def save_ai_problem_to_pool(
    problem_data: Dict[str, Any],
    creator_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ensures an LLM-generated bug is saved durably in public.ai_problems (without double-inserting
    if ai_generator already assigned a Supabase ID >= 100001) and marks it seen for the creator.
    """
    saved = dict(problem_data or {})
    existing_id = saved.get("id")
    authoritative_id: Optional[int] = None
    try:
        if existing_id is not None and int(existing_id) >= AI_PROBLEM_ID_THRESHOLD:
            authoritative_id = int(existing_id)
    except (TypeError, ValueError):
        authoritative_id = None

    if authoritative_id is None:
        inserted_id = insert_ai_problem_to_supabase(saved)
        if inserted_id is not None:
            authoritative_id = inserted_id
            saved["id"] = inserted_id

    if authoritative_id is not None and is_valid_user_id(creator_user_id) and has_supabase_service_key():
        try:
            _SUPABASE_HTTP.post(
                "/rest/v1/user_seen_ai_problems",
                params={"on_conflict": "user_id,problem_id"},
                json={
                    "user_id": creator_user_id,
                    "problem_id": int(authoritative_id),
                    "seen_at": datetime.now(timezone.utc).isoformat(),
                },
                headers=_supabase_headers(
                    prefer="resolution=ignore-duplicates,return=minimal",
                    use_service_role=True,
                ),
            )
        except Exception as exc:
            logger.warning("Could not mark newly created AI problem %s seen: %s", authoritative_id, exc)

    return saved


def fetch_ai_problem_by_id(problem_id: int) -> Optional[Dict[str, Any]]:
    """Public helper to fetch a single durable AI problem row from Supabase by ID."""
    return _fetch_supabase_ai_problem_by_id(problem_id)


def count_supabase_ai_problems(
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
) -> int:
    safe_cat = validate_category_filter(category)
    safe_diff = validate_difficulty_filter(difficulty)
    try:
        params: Dict[str, str] = {"select": "id"}
        if safe_cat:
            params["category"] = f"eq.{safe_cat}"
        if safe_diff:
            params["difficulty"] = f"eq.{safe_diff}"

        resp = _SUPABASE_HTTP.get(
            "/rest/v1/ai_problems",
            params=params,
            headers=_supabase_headers(prefer="count=exact", use_service_role=has_supabase_service_key()),
        )
        content_range = resp.headers.get("content-range", "")
        if "/" in content_range:
            total_str = content_range.split("/")[-1].strip()
            if total_str.isdigit():
                return int(total_str)
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list):
                return len(rows)
        elif resp.status_code != 404:
            logger.warning("Supabase count_supabase_ai_problems returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase count_supabase_ai_problems failed (%s): %s", type(exc).__name__, exc)
    return 0


def _fetch_supabase_ai_problem_by_id(problem_id: int) -> Optional[Dict[str, Any]]:
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/ai_problems",
            params={
                "id": f"eq.{int(problem_id)}",
                "select": "id,title,description,difficulty,category,tags,language,buggy_code,test_cases,hint",
                "limit": "1",
            },
            headers=_supabase_headers(use_service_role=has_supabase_service_key()),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                return _normalize_supabase_problem(rows[0])
    except Exception as exc:
        logger.warning("Supabase fetch AI problem #%s failed: %s", problem_id, exc)
    return None


# ---------------------------------------------------------------------------
# Problem Catalog Queries (In-Memory Cached Curated SQLite + Supabase AI Pool)
# ---------------------------------------------------------------------------

def _parse_json_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, list) else []
        except Exception:
            return []
    return []


def clear_catalog_cache() -> None:
    """Clears the in-memory static catalog snapshot cache (mainly for tests)."""
    with _CATALOG_CACHE_LOCK:
        _CATALOG_SNAPSHOTS.clear()


def _copy_catalog_problem(entry: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "id": entry["id"],
        "title": entry["title"],
        "description": entry["description"],
        "difficulty": entry["raw_difficulty"] or entry["difficulty"],
        "category": entry["category"],
        "tags": list(entry["tags"]),
        "language": entry["language"],
        "buggy_code": entry["buggy_code"],
        "test_cases": copy.deepcopy(entry["test_cases"]),
        "hint": entry["hint"],
    }
    if entry.get("sector"):
        out["sector"] = entry["sector"]
    if entry.get("bug_category"):
        out["bug_category"] = entry["bug_category"]
    if entry.get("followup_question"):
        out["followup_question"] = entry["followup_question"]
    return out


def get_cached_catalog_snapshot(mode: Optional[str] = None) -> Dict[str, Any]:
    """Lazily loads and caches a read-only static problem catalog in process memory."""
    norm_mode = normalize_mode(mode)
    db_path = get_problem_db_path(norm_mode)
    resolved_key = str(db_path.resolve())
    cache_key = (norm_mode, resolved_key)

    with _CATALOG_CACHE_LOCK:
        cached = _CATALOG_SNAPSHOTS.get(cache_key)
        if cached is not None:
            return cached

    conn = get_catalog_connection(norm_mode)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        table_cols = {c[1] for c in cur.execute("PRAGMA table_info(problems)").fetchall()}
        raw_rows = cur.execute("SELECT * FROM problems ORDER BY id ASC").fetchall()
    finally:
        conn.close()

    rows_list: List[Dict[str, Any]] = []
    by_id: Dict[int, Dict[str, Any]] = {}
    ordered_ids: List[int] = []
    hard_ids: List[int] = []
    diff_by_id: Dict[int, str] = {}
    cat_titles: Dict[str, Set[str]] = {}
    seen_titles: Set[str] = set()
    title_diff_totals: Dict[str, int] = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}

    for r in raw_rows:
        pid = int(r["id"])
        raw_title = r["title"] if "title" in table_cols else None
        title = str(raw_title or f"Challenge #{pid}").strip() or f"Challenge #{pid}"
        raw_diff = r["difficulty"] if "difficulty" in table_cols else ""
        norm_diff = normalize_difficulty_label(raw_diff, default="Medium")
        category = str((r["category"] if "category" in table_cols else None) or "General").strip() or "General"
        description = str((r["description"] if "description" in table_cols else None) or "")
        tags = _parse_json_list(r["tags"] if "tags" in table_cols else None)
        test_cases = _parse_json_list(r["test_cases"] if "test_cases" in table_cols else None)
        language = str((r["language"] if "language" in table_cols else None) or "python").strip() or "python"
        buggy_code = (r["buggy_code"] if "buggy_code" in table_cols else "") or ""
        hint = (r["hint"] if "hint" in table_cols else None) or None
        sector = (r["sector"] if "sector" in table_cols else None) or None
        bug_category = (r["bug_category"] if "bug_category" in table_cols else None) or None
        root_cause = (r["root_cause"] if "root_cause" in table_cols else None) or None
        followup_question = (r["followup_question"] if "followup_question" in table_cols else None) or None

        entry = {
            "id": pid,
            "title": title,
            "raw_title": raw_title or "",
            "description": description,
            "description_preview": description.strip().replace("\n", " ")[:150],
            "raw_difficulty": raw_diff or "",
            "difficulty": norm_diff,
            "category": category,
            "tags": tags,
            "clean_tags": [str(t).strip().lstrip("#") for t in tags if str(t).strip()],
            "language": language,
            "buggy_code": buggy_code,
            "test_cases": test_cases,
            "test_count": len(test_cases),
            "hint": hint,
            "sector": sector,
            "bug_category": bug_category,
            "root_cause": root_cause,
            "followup_question": followup_question,
        }
        rows_list.append(entry)
        by_id[pid] = entry
        ordered_ids.append(pid)
        diff_by_id[pid] = norm_diff
        if str(raw_diff or "").strip().lower() == "hard":
            hard_ids.append(pid)

        if raw_title:
            title_key = str(raw_title)
        else:
            title_key = str(pid)
        if title_key not in seen_titles:
            seen_titles.add(title_key)
            title_diff_totals[norm_diff] = title_diff_totals.get(norm_diff, 0) + 1
        cat_titles.setdefault(category, set()).add(title_key)

    categories = [{"name": k, "count": len(cat_titles[k])} for k in sorted(cat_titles.keys())]
    snapshot: Dict[str, Any] = {
        "mode": norm_mode,
        "rows": tuple(rows_list),
        "by_id": by_id,
        "ordered_ids": tuple(ordered_ids),
        "hard_ids": tuple(hard_ids),
        "diff_by_id": diff_by_id,
        "title_diff_totals": title_diff_totals,
        "categories_summary": {"total": sum(len(v) for v in cat_titles.values()), "categories": categories},
        "has_sector_col": "sector" in table_cols,
        "has_bug_cat_col": "bug_category" in table_cols,
    }

    with _CATALOG_CACHE_LOCK:
        existing = _CATALOG_SNAPSHOTS.get(cache_key)
        if existing is not None:
            return existing
        _CATALOG_SNAPSHOTS[cache_key] = snapshot
        return snapshot


def fetch_catalog_problem_by_id(problem_id: int, mode: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Returns a shallow copy of a static catalog problem row from memory cache, or None."""
    snap = get_cached_catalog_snapshot(mode)
    entry = snap["by_id"].get(int(problem_id))
    return _copy_catalog_problem(entry) if entry else None


def fetch_daily_catalog_problem(ist_date_str: str, mode: Optional[str] = "practice") -> Optional[Dict[str, Any]]:
    """Deterministically picks today's Hard (or fallback catalog) daily bug from memory cache."""
    snap = get_cached_catalog_snapshot(mode)
    candidate_ids = snap["hard_ids"] or snap["ordered_ids"]
    if not candidate_ids:
        return None
    idx = int(hashlib.sha256(ist_date_str.encode("utf-8")).hexdigest(), 16) % len(candidate_ids)
    daily_id = candidate_ids[idx]
    entry = snap["by_id"].get(daily_id)
    if not entry:
        return None
    return {
        "id": entry["id"],
        "title": entry["title"],
        "difficulty": entry["raw_difficulty"] or entry["difficulty"],
        "category": entry["category"],
        "tags": list(entry["tags"]),
    }


def list_catalog_problems_snapshot(
    mode: Optional[str] = None,
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    sector: Optional[str] = None,
    bug_category: Optional[str] = None,
    sort: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    """Filters, deduplicates by title, sorts, and paginates a catalog entirely in memory."""
    snap = get_cached_catalog_snapshot(mode)
    cat_low = category.lower() if category else None
    diff_low = difficulty.lower() if difficulty else None
    sec_low = sector.lower() if (sector and snap["has_sector_col"]) else None
    bug_low = bug_category.lower() if (bug_category and snap["has_bug_cat_col"]) else None

    deduped_by_title: Dict[str, Dict[str, Any]] = {}
    for entry in snap["rows"]:
        if cat_low and entry["category"].lower() != cat_low:
            continue
        if diff_low and entry["difficulty"].lower() != diff_low:
            continue
        if sec_low and str(entry.get("sector") or "").lower() != sec_low:
            continue
        if bug_low and str(entry.get("bug_category") or "").lower() != bug_low:
            continue
        t_key = entry["raw_title"] if entry["raw_title"] else f"__id_{entry['id']}"
        existing = deduped_by_title.get(t_key)
        if existing is None or entry["id"] < existing["id"]:
            deduped_by_title[t_key] = entry

    items = list(deduped_by_title.values())
    sort_key = str(sort or "").strip().lower()
    if sort_key == "difficulty":
        items.sort(key=lambda e: (DIFFICULTY_ORDER.get(e["difficulty"], 4), e["id"]))
    elif sort_key == "id":
        items.sort(key=lambda e: e["id"])
    else:
        items.sort(key=lambda e: (((e["id"] * 1103515245 + 12345) & 2147483647), e["id"]))

    total = len(items)
    safe_offset = max(0, int(offset))
    safe_limit = max(1, int(limit))
    return {
        "total": total,
        "rows": items[safe_offset : safe_offset + safe_limit],
    }


def fetch_categories_summary(mode: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns deduplicated track counts from the selected mode's in-memory catalog cache.
    """
    snap = get_cached_catalog_snapshot(mode)
    summary = snap["categories_summary"]
    return {
        "total": summary["total"],
        "categories": [dict(c) for c in summary["categories"]],
    }


def fetch_random_problem(
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    exclude_id: Optional[int] = None,
    mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    safe_cat = validate_category_filter(category)
    safe_diff = validate_difficulty_filter(difficulty)
    snap = get_cached_catalog_snapshot(mode)

    cat_low = safe_cat.lower() if safe_cat else None
    diff_low = safe_diff.lower() if safe_diff else None
    excl = int(exclude_id) if exclude_id is not None else None

    all_matching = [
        entry for entry in snap["rows"]
        if (not cat_low or entry["category"].lower() == cat_low)
        and (not diff_low or entry["difficulty"].lower() == diff_low)
    ]
    if not all_matching:
        return None

    candidates = (
        [entry for entry in all_matching if entry["id"] != excl]
        if excl is not None
        else all_matching
    )
    if not candidates:
        candidates = all_matching
    return _copy_catalog_problem(random.choice(candidates))


def fetch_problem_eval_data(
    problem_id: int,
    mode: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Fetches test_cases + buggy_code from Supabase (AI IDs >= 100000) or cached catalog (< 100000)."""
    pid = int(problem_id)
    if pid >= AI_PROBLEM_ID_THRESHOLD:
        prob = _fetch_supabase_ai_problem_by_id(pid)
        if prob:
            return prob.get("test_cases", []), prob.get("buggy_code")
        return [], None

    entry = get_cached_catalog_snapshot(mode)["by_id"].get(pid)
    if not entry:
        return [], None
    return copy.deepcopy(entry["test_cases"]), entry["buggy_code"]


def fetch_problem_hint(problem_id: int, mode: Optional[str] = None) -> Optional[str]:
    pid = int(problem_id)
    if pid >= AI_PROBLEM_ID_THRESHOLD:
        prob = _fetch_supabase_ai_problem_by_id(pid)
        return prob.get("hint") if prob else None

    entry = get_cached_catalog_snapshot(mode)["by_id"].get(pid)
    return entry["hint"] if (entry and entry["hint"]) else None


def fetch_real_world_post_solve_details(problem_id: int) -> Optional[Dict[str, Optional[str]]]:
    """Fetches post-solve incident metadata (root_cause & followup_question) strictly after passing."""
    try:
        entry = get_cached_catalog_snapshot("real_world")["by_id"].get(int(problem_id))
        if not entry:
            return None
        return {
            "sector": str(entry.get("sector") or entry.get("category") or ""),
            "bug_category": str(entry.get("bug_category") or ""),
            "root_cause": str(entry.get("root_cause") or ""),
            "followup_question": str(entry.get("followup_question") or ""),
        }
    except Exception as exc:
        logger.debug("Post-solve details lookup skipped for real_world #%s: %s", problem_id, exc)
        return None


# ---------------------------------------------------------------------------
# User Profiles, Permanent Supabase user_solves & Leaderboard
# ---------------------------------------------------------------------------

def calculate_solve_points(
    next_streak: int,
    time_seconds: int = 0,
    multiplier: float = 1.0,
) -> int:
    """Computes total points for a passing patch including Surgical Patch multiplier."""
    safe_mult = min(2.0, max(1.0, float(multiplier or 1.0)))
    time_bonus = max(0, 60 - max(0, int(time_seconds or 0)))
    base_points = 100 + (max(1, int(next_streak)) * 10) + time_bonus
    return int(round(base_points * safe_mult))


def _supabase_get_profile_rows(
    params: Dict[str, str],
    access_token: Optional[str] = None,
    use_service_role: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Queries Supabase user_profiles with automatic column fallback for older schemas."""
    select_variants = (
        "id,username,full_name,score,streak,max_streak,last_streak_date,solves,tier,github_username,location,bio,portfolio_url,preferred_language",
        "id,username,score,streak,max_streak,last_streak_date,solves,tier,github_username,location,bio,portfolio_url,preferred_language",
        "id,username,score,streak,max_streak,last_streak_date,solves,tier",
        "id,username,score,solves,streak,tier",
        "id,username,score,streak,solves,tier",
    )
    for select_cols in select_variants:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/user_profiles",
            params={**params, "select": select_cols},
            headers=_supabase_headers(
                access_token=access_token,
                use_service_role=use_service_role,
            ),
        )
        if resp.status_code == 200:
            rows = resp.json()
            return rows if isinstance(rows, list) else []
        if resp.status_code != 400:
            logger.warning("Supabase user_profiles SELECT returned HTTP %s", resp.status_code)
            return None
    return None


def fetch_user_profile(user_id: str, access_token: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not is_valid_user_id(user_id):
        return None

    try:
        use_srv = has_supabase_service_key()
        rows = _supabase_get_profile_rows(
            {"id": f"eq.{user_id}"},
            access_token=None if use_srv else access_token,
            use_service_role=use_srv,
        )
        if rows:
            r = rows[0]
            streak_val = int(r.get("streak") or 0)
            max_streak_val = max(int(r.get("max_streak") or 0), streak_val)
            resolved_full, resolved_handle = _resolve_profile_identity(r)
            out: Dict[str, Any] = {
                "id": r.get("id"),
                "full_name": resolved_full,
                "username": resolved_handle,
                "score": int(r.get("score") or 0),
                "streak": streak_val,
                "max_streak": max_streak_val,
                "solves": int(r.get("solves") or 0),
                "tier": r.get("tier") or "free",
                "github_username": str(r.get("github_username") or ""),
                "location": str(r.get("location") or ""),
                "bio": str(r.get("bio") or ""),
                "portfolio_url": str(r.get("portfolio_url") or ""),
                "preferred_language": str(r.get("preferred_language") or "python"),
                "source": "supabase",
            }
            if r.get("last_streak_date") is not None:
                out["last_streak_date"] = r.get("last_streak_date")
            return out
    except Exception as exc:
        logger.warning("Supabase fetch_user_profile failed: %s", exc)

    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, username, full_name, score, streak, max_streak, last_streak_date, solves, tier,
                   github_username, location, bio, portfolio_url, preferred_language
            FROM user_profiles WHERE id = ?
            """,
            (user_id,),
        )
        row = cursor.fetchone()
        if row:
            streak_val = int(row[4] or 0)
            resolved_full, resolved_handle = _resolve_profile_identity({"username": row[1], "full_name": row[2]})
            out = {
                "id": row[0],
                "full_name": resolved_full,
                "username": resolved_handle,
                "score": int(row[3] or 0),
                "streak": streak_val,
                "max_streak": max(int(row[5] or 0), streak_val),
                "solves": int(row[7] or 0),
                "tier": row[8] or "free",
                "github_username": str(row[9] or ""),
                "location": str(row[10] or ""),
                "bio": str(row[11] or ""),
                "portfolio_url": str(row[12] or ""),
                "preferred_language": str(row[13] or "python"),
                "source": "sqlite",
            }
            if row[6] is not None:
                out["last_streak_date"] = row[6]
            return out
    except Exception as exc:
        logger.warning("SQLite fetch_user_profile failed: %s", exc)
    finally:
        if conn:
            conn.close()

    return None


def ensure_user_profile(user_id: str, username: Optional[str] = None) -> Dict[str, Any]:
    """Creates a default user_profiles row server-side (via service role) if one does not exist."""
    clean_name = _sanitize_username(username)
    clean_handle = _extract_valid_handle(clean_name)
    profile = {
        "id": user_id,
        "full_name": clean_name,
        "username": clean_handle,
        "streak": 0,
        "max_streak": 0,
        "score": 0,
        "solves": 0,
        "tier": "free",
    }
    if is_valid_user_id(user_id) and not _is_dummy_test_account(user_id, clean_name):
        _upsert_supabase_profile(profile, access_token=None)
        _upsert_sqlite_profile(profile)
        invalidate_leaderboard_cache()
    return profile


class UsernameConflictError(ValueError):
    """Raised when a requested username handle is already claimed (case-insensitive)."""


_USERNAME_HANDLE_RE = re.compile(r"^[a-zA-Z0-9_-]{3,20}$")
_GITHUB_USERNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9]|-(?=[a-zA-Z0-9])){0,38}$")
_PROFILE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PROFILE_ALLOWED_LANGUAGES = ("python", "javascript", "typescript", "java", "cpp", "go")
_FULL_NAME_MAX_LEN = 60
_USERNAME_MIN_LEN = 3
_USERNAME_MAX_LEN = 20
_GITHUB_MAX_LEN = 39
_LOCATION_MAX_LEN = 80
_BIO_MAX_LEN = 120
_PORTFOLIO_URL_MAX_LEN = 300


def _extract_valid_handle(raw_val: Any) -> Optional[str]:
    text = _PROFILE_CTRL_RE.sub("", str(raw_val or "")).strip()
    if text and text.lower() != "engineer" and _USERNAME_HANDLE_RE.fullmatch(text):
        return text
    return None


def _resolve_profile_identity(row: Optional[Dict[str, Any]], fallback_name: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Returns authoritative (full_name, username_handle_or_none) without leaking broken null/empty handles."""
    data = row or {}
    raw_full = _PROFILE_CTRL_RE.sub("", str(data.get("full_name") or "")).strip()
    raw_user = _PROFILE_CTRL_RE.sub("", str(data.get("username") or "")).strip()
    handle = _extract_valid_handle(raw_user)
    fallback = _PROFILE_CTRL_RE.sub("", str(fallback_name or "")).strip()
    full_name = raw_full or raw_user or fallback or "Engineer"
    return full_name[:_FULL_NAME_MAX_LEN], handle


def _escape_ilike_literal(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _is_username_taken_by_other(handle: str, exclude_user_id: str) -> bool:
    """Checks case-insensitive handle uniqueness across Supabase and local SQLite."""
    target_lower = handle.strip().lower()
    if not target_lower:
        return False

    if SUPABASE_URL and SUPABASE_KEY:
        try:
            use_srv = has_supabase_service_key()
            esc_handle = _escape_ilike_literal(handle)
            rows = _supabase_get_profile_rows(
                {"username": f"ilike.{esc_handle}", "limit": "20"},
                use_service_role=use_srv,
            )
            if rows:
                for r in rows:
                    rid = str(r.get("id") or "")
                    uname = str(r.get("username") or "").strip().lower()
                    if rid and rid != exclude_user_id and uname == target_lower:
                        return True
        except Exception as exc:
            logger.warning("Supabase username uniqueness check failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        row = conn.execute(
            """
            SELECT id FROM user_profiles
            WHERE LOWER(TRIM(COALESCE(username, ''))) = LOWER(?)
              AND id != ?
            LIMIT 1
            """,
            (handle, exclude_user_id),
        ).fetchone()
        if row:
            return True
    except Exception as exc:
        logger.warning("SQLite username uniqueness check failed: %s", exc)
    finally:
        if conn:
            conn.close()
    return False


def validate_profile_settings_payload(raw_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Validates and normalizes user-editable profile settings strictly (never handles email)."""
    def _clean_text(val: Any) -> str:
        return _PROFILE_CTRL_RE.sub("", str(val or "")).strip()

    raw_name = raw_payload.get("full_name") if raw_payload.get("full_name") is not None else raw_payload.get("username")
    full_name = _clean_text(raw_name)
    if not full_name:
        raise ValueError("Full Name is required.")
    if len(full_name) > _FULL_NAME_MAX_LEN:
        raise ValueError(f"Full Name must be {_FULL_NAME_MAX_LEN} characters or fewer.")

    username_provided = "username" in raw_payload and raw_payload.get("username") is not None
    cleaned_username: Optional[str] = None
    if username_provided:
        candidate_handle = _clean_text(raw_payload.get("username"))
        if candidate_handle:
            if not _USERNAME_HANDLE_RE.fullmatch(candidate_handle):
                raise ValueError(
                    "Username must be 3–20 characters and contain only letters, numbers, underscores, or hyphens."
                )
            cleaned_username = candidate_handle
        else:
            cleaned_username = ""

    raw_github = raw_payload.get("github_username") if raw_payload.get("github_username") is not None else raw_payload.get("github")
    github_username = _clean_text(raw_github)
    if github_username:
        if len(github_username) > _GITHUB_MAX_LEN or not _GITHUB_USERNAME_RE.fullmatch(github_username):
            raise ValueError(
                "GitHub Username must be 1-39 characters (letters, numbers, or single hyphens, with no leading or trailing hyphen)."
            )

    raw_url = raw_payload.get("portfolio_url") if raw_payload.get("portfolio_url") is not None else raw_payload.get("website")
    portfolio_url = _clean_text(raw_url)
    if portfolio_url:
        if len(portfolio_url) > _PORTFOLIO_URL_MAX_LEN:
            raise ValueError(f"Portfolio / LinkedIn URL must be {_PORTFOLIO_URL_MAX_LEN} characters or fewer.")
        if any(ch.isspace() for ch in portfolio_url):
            raise ValueError("Portfolio / LinkedIn URL cannot contain whitespace.")
        parsed = urlsplit(portfolio_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or (
            "." not in host and host != "localhost"
        ):
            raise ValueError("Portfolio / LinkedIn URL must be a valid https:// or http:// URL.")

    location = _clean_text(raw_payload.get("location"))
    if len(location) > _LOCATION_MAX_LEN:
        raise ValueError(f"Location / University must be {_LOCATION_MAX_LEN} characters or fewer.")

    bio = _clean_text(raw_payload.get("bio"))
    if len(bio) > _BIO_MAX_LEN:
        raise ValueError(f"Headline / Bio must be {_BIO_MAX_LEN} characters or fewer.")

    raw_lang = _clean_text(
        raw_payload.get("preferred_language")
        if raw_payload.get("preferred_language") is not None
        else raw_payload.get("language")
    ).lower()
    preferred_language = raw_lang if raw_lang in _PROFILE_ALLOWED_LANGUAGES else "python"

    return {
        "full_name": full_name,
        "username": cleaned_username,
        "username_provided": username_provided,
        "github_username": github_username,
        "location": location,
        "bio": bio,
        "portfolio_url": portfolio_url,
        "preferred_language": preferred_language,
    }


def update_user_profile_settings(
    user_id: str,
    verified_email: str,
    raw_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Validates and persists Profile & Bio settings (full_name + unique username) without allowing email modification."""
    if not is_valid_user_id(user_id):
        raise ValueError("Invalid authenticated user identifier.")

    cleaned = validate_profile_settings_payload(raw_payload)
    existing = fetch_user_profile(user_id=user_id)
    if not existing:
        existing = ensure_user_profile(user_id=user_id, username=cleaned["full_name"])

    if cleaned["username_provided"]:
        next_username: Optional[str] = cleaned["username"] or None
    else:
        next_username = _extract_valid_handle(existing.get("username"))

    if next_username and _is_username_taken_by_other(next_username, user_id):
        raise UsernameConflictError("Username is already taken. Please choose another.")

    now_iso = datetime.now(timezone.utc).isoformat()
    if has_supabase_service_key():
        headers = _supabase_headers(
            prefer="return=minimal",
            use_service_role=True,
        )
        full_patch: Dict[str, Any] = {
            "full_name": cleaned["full_name"],
            "username": next_username,
            "github_username": cleaned["github_username"],
            "location": cleaned["location"],
            "bio": cleaned["bio"],
            "portfolio_url": cleaned["portfolio_url"],
            "preferred_language": cleaned["preferred_language"],
            "last_active": now_iso,
        }
        legacy_handle = next_username or cleaned["full_name"]
        patch_candidates = [
            full_patch,
            {
                "username": legacy_handle,
                "github_username": cleaned["github_username"],
                "location": cleaned["location"],
                "bio": cleaned["bio"],
                "portfolio_url": cleaned["portfolio_url"],
                "preferred_language": cleaned["preferred_language"],
                "last_active": now_iso,
            },
            {"username": legacy_handle, "last_active": now_iso},
        ]
        for patch_body in patch_candidates:
            try:
                resp = _SUPABASE_HTTP.patch(
                    "/rest/v1/user_profiles",
                    params={"id": f"eq.{user_id}"},
                    json=patch_body,
                    headers=headers,
                )
                if resp.status_code in (200, 204):
                    break
                resp_body_lower = (resp.text or "").lower()
                if resp.status_code == 409 or "23505" in resp_body_lower or "duplicate key" in resp_body_lower:
                    raise UsernameConflictError("Username is already taken. Please choose another.")
                if resp.status_code != 400:
                    logger.warning("Supabase profile settings PATCH returned HTTP %s", resp.status_code)
                    break
            except UsernameConflictError:
                raise
            except Exception as exc:
                logger.warning("Supabase profile settings PATCH failed: %s", exc)
                break

    conn = None
    try:
        conn = get_runtime_connection()
        conn.execute(
            """
            INSERT INTO user_profiles (
                id, full_name, username, streak, max_streak, last_streak_date, score, solves, tier,
                github_username, location, bio, portfolio_url, preferred_language, last_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(id) DO UPDATE SET
                full_name = excluded.full_name,
                username = excluded.username,
                github_username = excluded.github_username,
                location = excluded.location,
                bio = excluded.bio,
                portfolio_url = excluded.portfolio_url,
                preferred_language = excluded.preferred_language,
                last_active = CURRENT_TIMESTAMP
            """,
            (
                user_id,
                cleaned["full_name"],
                next_username,
                int(existing.get("streak") or 0),
                int(existing.get("max_streak") or existing.get("streak") or 0),
                existing.get("last_streak_date"),
                int(existing.get("score") or 0),
                int(existing.get("solves") or 0),
                str(existing.get("tier") or "free"),
                cleaned["github_username"],
                cleaned["location"],
                cleaned["bio"],
                cleaned["portfolio_url"],
                cleaned["preferred_language"],
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise UsernameConflictError("Username is already taken. Please choose another.")
    except Exception as exc:
        logger.warning("SQLite profile settings update error: %s", exc)
    finally:
        if conn:
            conn.close()

    invalidate_leaderboard_cache()
    return {
        "id": user_id,
        "full_name": cleaned["full_name"],
        "display_name": cleaned["full_name"],
        "username": next_username,
        "email": str(verified_email or "").strip(),
        "github_username": cleaned["github_username"],
        "github": cleaned["github_username"],
        "location": cleaned["location"],
        "bio": cleaned["bio"],
        "portfolio_url": cleaned["portfolio_url"],
        "website": cleaned["portfolio_url"],
        "preferred_language": cleaned["preferred_language"],
        "language": cleaned["preferred_language"],
    }


def _normalize_iso_utc(raw_ts: Any) -> Optional[str]:
    if not raw_ts:
        return None
    s = str(raw_ts).strip()
    if not s:
        return None
    try:
        # Handle SQLite "YYYY-MM-DD HH:MM:SS" or ISO strings
        cleaned = s.replace(" ", "T")
        if cleaned.endswith("Z"):
            dt = datetime.fromisoformat(cleaned[:-1] + "+00:00")
        elif "+" in cleaned[10:] or "-" in cleaned[10:]:
            dt = datetime.fromisoformat(cleaned)
        else:
            dt = datetime.fromisoformat(cleaned).replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return s


def fetch_user_solve_history(
    user_id: str,
    access_token: Optional[str] = None,
    limit: int = 1000,
) -> List[Dict[str, Any]]:
    """Fetches real solve timestamps, modes & grades from Supabase user_solves (with runtime SQLite fallback)."""
    if not is_valid_user_id(user_id):
        return []

    rows_out: List[Dict[str, Any]] = []
    use_srv = has_supabase_service_key()
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/user_solves",
            params={
                "user_id": f"eq.{user_id}",
                "select": "problem_id,mode,best_points,best_grade,solved_at",
                "order": "solved_at.desc",
                "limit": str(min(2000, max(1, int(limit)))),
            },
            headers=_supabase_headers(
                access_token=None if use_srv else access_token,
                use_service_role=use_srv or not bool(access_token),
            ),
        )
        if resp.status_code == 400:
            # Fallback if Supabase table hasn't added `mode` column yet
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_solves",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "problem_id,best_points,best_grade,solved_at",
                    "order": "solved_at.desc",
                    "limit": str(min(2000, max(1, int(limit)))),
                },
                headers=_supabase_headers(
                    access_token=None if use_srv else access_token,
                    use_service_role=use_srv or not bool(access_token),
                ),
            )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                for r in data:
                    if r.get("problem_id") is None:
                        continue
                    rows_out.append({
                        "problem_id": int(r["problem_id"]),
                        "mode": normalize_mode(r.get("mode")),
                        "best_points": int(r.get("best_points") or 0),
                        "best_grade": str(r.get("best_grade") or "Refactor"),
                        "solved_at": _normalize_iso_utc(r.get("solved_at")),
                    })
                return rows_out
        else:
            logger.warning(
                "Supabase user_solves SELECT HTTP %s: %s",
                resp.status_code,
                (resp.text or "")[:200],
            )
    except Exception as exc:
        logger.warning("Supabase fetch_user_solve_history failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT problem_id, COALESCE(mode, 'practice'), best_points, best_grade, solved_at
            FROM user_solves
            WHERE user_id = ?
            ORDER BY solved_at DESC
            LIMIT ?
            """,
            (user_id, min(2000, max(1, int(limit)))),
        )
        for pid, row_mode, pts, grade, ts in cursor.fetchall():
            rows_out.append({
                "problem_id": int(pid),
                "mode": normalize_mode(row_mode),
                "best_points": int(pts or 0),
                "best_grade": str(grade or "Refactor"),
                "solved_at": _normalize_iso_utc(ts),
            })
    except Exception as exc:
        logger.warning("SQLite fetch_user_solve_history failed: %s", exc)
    finally:
        if conn:
            conn.close()

    return rows_out


def compute_activity_summary(solve_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes solve_dates, 365-day daily_activity, total_active_days, current_streak, and max_streak."""
    solve_dates: List[str] = []
    day_counts: Dict[str, int] = {}

    for r in solve_rows:
        ts = r.get("solved_at")
        if not ts:
            continue
        solve_dates.append(ts)
        day_str = str(ts)[:10]
        if len(day_str) == 10:
            day_counts[day_str] = day_counts.get(day_str, 0) + 1

    today_utc = datetime.now(timezone.utc).date()
    cutoff_utc = today_utc - timedelta(days=364)

    daily_activity = [
        {"date": d_str, "count": cnt}
        for d_str, cnt in sorted(day_counts.items())
        if d_str >= cutoff_utc.isoformat()
    ]

    sorted_days = sorted(datetime.strptime(d, "%Y-%m-%d").date() for d in day_counts.keys())
    total_active_days = len(sorted_days)

    max_streak = 0
    run = 0
    prev_day = None
    for d in sorted_days:
        if prev_day is not None and (d - prev_day).days == 1:
            run += 1
        else:
            run = 1
        if run > max_streak:
            max_streak = run
        prev_day = d

    current_streak = 0
    if sorted_days:
        day_set = set(sorted_days)
        cursor_day = today_utc if today_utc in day_set else (today_utc - timedelta(days=1))
        while cursor_day in day_set:
            current_streak += 1
            cursor_day -= timedelta(days=1)

    return {
        "solve_dates": solve_dates,
        "daily_activity": daily_activity,
        "total_active_days": total_active_days,
        "current_streak": current_streak,
        "max_streak": max_streak,
    }


_IST_TZ = timezone(timedelta(hours=5, minutes=30))


def get_ist_today_yesterday() -> Tuple[str, str]:
    """Returns (today_ist, yesterday_ist) as 'YYYY-MM-DD' strings in IST (UTC+05:30)."""
    now_ist = datetime.now(_IST_TZ)
    today_str = now_ist.strftime("%Y-%m-%d")
    yesterday_str = (now_ist - timedelta(days=1)).strftime("%Y-%m-%d")
    return today_str, yesterday_str


def _to_ist_date_from_ts(raw_ts: Any) -> Optional[str]:
    if not raw_ts:
        return None
    s = str(raw_ts).strip()
    if not s:
        return None
    try:
        cleaned = s.replace(" ", "T")
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IST_TZ).strftime("%Y-%m-%d")
    except Exception:
        return s[:10] if len(s) >= 10 else None


def get_effective_streak(
    stored_streak: int,
    last_streak_date: Optional[str],
    today_str: Optional[str] = None,
    yesterday_str: Optional[str] = None,
) -> int:
    """Returns active streak if last solve was today or yesterday (IST), else 0."""
    if today_str is None or yesterday_str is None:
        today_str, yesterday_str = get_ist_today_yesterday()
    clean_last = str(last_streak_date or "").strip()
    if clean_last not in (today_str, yesterday_str):
        return 0
    return max(0, int(stored_streak or 0))


def compute_ist_streak_summary(
    solve_rows: List[Dict[str, Any]],
    today_str: Optional[str] = None,
    yesterday_str: Optional[str] = None,
) -> Dict[str, Any]:
    """Computes day-based IST current_streak, max_streak, and last_streak_date from solve history."""
    if today_str is None or yesterday_str is None:
        today_str, yesterday_str = get_ist_today_yesterday()

    ist_days = set()
    for r in solve_rows or []:
        day_ist = _to_ist_date_from_ts(r.get("solved_at"))
        if day_ist and len(day_ist) == 10:
            try:
                ist_days.add(datetime.strptime(day_ist, "%Y-%m-%d").date())
            except ValueError:
                pass

    if not ist_days:
        return {"current_streak": 0, "max_streak": 0, "last_streak_date": None}

    sorted_days = sorted(ist_days)
    last_streak_date = sorted_days[-1].isoformat()

    max_streak = 0
    run = 0
    prev_day = None
    for d in sorted_days:
        if prev_day is not None and (d - prev_day).days == 1:
            run += 1
        else:
            run = 1
        if run > max_streak:
            max_streak = run
        prev_day = d

    today_date = datetime.strptime(today_str, "%Y-%m-%d").date()
    yesterday_date = datetime.strptime(yesterday_str, "%Y-%m-%d").date()

    current_streak = 0
    if today_date in ist_days:
        cursor = today_date
    elif yesterday_date in ist_days:
        cursor = yesterday_date
    else:
        cursor = None

    while cursor is not None and cursor in ist_days:
        current_streak += 1
        cursor -= timedelta(days=1)

    return {
        "current_streak": current_streak,
        "max_streak": max_streak,
        "last_streak_date": last_streak_date,
    }


def compute_next_daily_streak(
    stored_streak: int,
    last_streak_date: Optional[str],
    max_streak: int = 0,
    today_str: Optional[str] = None,
    yesterday_str: Optional[str] = None,
) -> Tuple[int, int, str]:
    """Applies LeetCode-style once-per-day IST streak increment with missed-day reset."""
    if today_str is None or yesterday_str is None:
        today_str, yesterday_str = get_ist_today_yesterday()

    clean_last = str(last_streak_date or "").strip()
    effective_prev = get_effective_streak(
        stored_streak=stored_streak,
        last_streak_date=clean_last,
        today_str=today_str,
        yesterday_str=yesterday_str,
    )

    if clean_last == today_str:
        new_streak = max(1, effective_prev)
    elif clean_last == yesterday_str:
        new_streak = effective_prev + 1
    else:
        new_streak = 1

    new_max = max(int(max_streak or 0), new_streak)
    return new_streak, new_max, today_str


def compute_rank_tier(score: int, raw_tier: Optional[str] = None) -> str:
    clean = str(raw_tier or "").strip()
    if clean and clean.lower() not in ("free", "default", "none"):
        return clean
    if score >= 5000:
        return "Principal Auditor"
    if score >= 2500:
        return "Staff Bug Hunter"
    if score >= 1000:
        return "Bug Hunter III"
    if score >= 300:
        return "Bug Hunter II"
    return "Bug Hunter I"


def _enrich_recent_solves_metadata(solve_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not solve_rows:
        return []
    pids_by_mode: Dict[str, List[int]] = {m: [] for m in VALID_MODES}
    for r in solve_rows:
        if r.get("problem_id") is not None:
            pids_by_mode[normalize_mode(r.get("mode"))].append(int(r["problem_id"]))

    meta_map: Dict[Tuple[str, int], Dict[str, str]] = {}
    for catalog_mode in VALID_MODES:
        unique_pids = set(pids_by_mode[catalog_mode])
        if not unique_pids:
            continue
        try:
            snap_by_id = get_cached_catalog_snapshot(catalog_mode)["by_id"]
            for pid in unique_pids:
                entry = snap_by_id.get(pid)
                if entry:
                    meta_map[(catalog_mode, pid)] = {
                        "title": entry["title"],
                        "difficulty": entry["difficulty"],
                        "category": entry["category"],
                    }
        except Exception as exc:
            logger.debug("Catalog metadata enrichment skipped for %s: %s", catalog_mode, exc)

    enriched: List[Dict[str, Any]] = []
    for r in solve_rows:
        pid = int(r["problem_id"])
        row_mode = normalize_mode(r.get("mode"))
        meta = meta_map.get((row_mode, pid))
        if not meta and pid >= AI_PROBLEM_ID_THRESHOLD:
            ai_prob = _fetch_supabase_ai_problem_by_id(pid)
            if ai_prob:
                meta = {
                    "title": str(ai_prob.get("title") or f"Challenge #{pid}"),
                    "difficulty": normalize_difficulty_label(ai_prob.get("difficulty"), default="Medium"),
                    "category": str(ai_prob.get("category") or "General"),
                }
        enriched.append({
            "problem_id": pid,
            "mode": row_mode,
            "title": meta["title"] if meta else f"Challenge #{pid}",
            "difficulty": meta["difficulty"] if meta else "",
            "category": meta["category"] if meta else "",
            "best_points": int(r.get("best_points") or 0),
            "best_grade": str(r.get("best_grade") or "Refactor"),
            "solved_at": r.get("solved_at"),
        })
    return enriched


def _lookup_public_user_row(identifier: str) -> Optional[Dict[str, Any]]:
    """
    Safely looks up a non-mock user_profiles row by UUID or username (PostgREST & SQLite injection safe).
    Selects only public columns (never email or auth credentials).
    """
    clean_val = re.sub(r"[\x00-\x1f\x7f,*()%\"'\\;]", "", str(identifier or "")).strip()[:64]
    if not clean_val or clean_val.startswith(("mock_", "test_")):
        return None

    is_uuid = is_valid_user_id(clean_val)
    use_srv = has_supabase_service_key()

    try:
        if is_uuid:
            rows = _supabase_get_profile_rows(
                {"id": f"eq.{clean_val}", "limit": "1"},
                use_service_role=use_srv,
            )
            if rows:
                rid = str(rows[0].get("id") or "")
                if rid and not rid.startswith(("mock_", "test_")):
                    return rows[0]
        else:
            esc_val = _escape_ilike_literal(clean_val)
            rows = _supabase_get_profile_rows(
                {"username": f"ilike.{esc_val}", "order": "score.desc", "limit": "10"},
                use_service_role=use_srv,
            )
            target_lower = clean_val.lower()
            if rows:
                for r in rows:
                    rid = str(r.get("id") or "")
                    uname = str(r.get("username") or "").strip().lower()
                    if rid and not rid.startswith(("mock_", "test_")) and uname == target_lower:
                        return r

            rows_all = _supabase_get_profile_rows(
                {"order": "score.desc", "limit": "500"},
                use_service_role=use_srv,
            )
            if rows_all:
                for r in rows_all:
                    rid = str(r.get("id") or "")
                    uname = str(r.get("username") or "").strip().lower()
                    fname = str(r.get("full_name") or "").strip().lower()
                    if rid and not rid.startswith(("mock_", "test_")) and (uname == target_lower or fname == target_lower):
                        return r
    except Exception as exc:
        logger.warning("Supabase _lookup_public_user_row failed: %s", exc)

    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        if is_uuid:
            cursor.execute(
                """
                SELECT id, username, full_name, score, streak, max_streak, last_streak_date, solves, tier
                FROM user_profiles
                WHERE id = ?
                  AND id NOT LIKE 'mock_%'
                  AND id NOT LIKE 'test_%'
                LIMIT 1
                """,
                (clean_val,),
            )
        else:
            cursor.execute(
                """
                SELECT id, username, full_name, score, streak, max_streak, last_streak_date, solves, tier
                FROM user_profiles
                WHERE (
                    LOWER(TRIM(COALESCE(username, ''))) = LOWER(?)
                    OR LOWER(TRIM(COALESCE(full_name, ''))) = LOWER(?)
                )
                  AND id NOT LIKE 'mock_%'
                  AND id NOT LIKE 'test_%'
                ORDER BY CASE WHEN LOWER(TRIM(COALESCE(username, ''))) = LOWER(?) THEN 0 ELSE 1 END, score DESC
                LIMIT 1
                """,
                (clean_val, clean_val, clean_val),
            )
        row = cursor.fetchone()
        if row:
            return {
                "id": row[0],
                "username": row[1],
                "full_name": row[2],
                "score": row[3],
                "streak": row[4],
                "max_streak": row[5],
                "last_streak_date": row[6],
                "solves": row[7],
                "tier": row[8],
            }
    except Exception as exc:
        logger.warning("SQLite _lookup_public_user_row failed: %s", exc)
    finally:
        if conn:
            conn.close()

    return None


def _leaderboard_cache_scope_key() -> Tuple[str, bool, str]:
    try:
        runtime_key = str(RUNTIME_DB_PATH.resolve())
    except Exception:
        runtime_key = str(RUNTIME_DB_PATH)
    return (SUPABASE_URL, has_supabase_service_key(), runtime_key)


def invalidate_leaderboard_cache() -> None:
    """Clears short-lived leaderboard and global-rank caches immediately on solve/profile mutation."""
    with _LEADERBOARD_CACHE_LOCK:
        _LEADERBOARD_RANKINGS_CACHE.clear()
        _LEADERBOARD_PAGE_CACHE.clear()


_DUMMY_TEST_USERNAMES = frozenset({"activitytester", "consistencytester", "streaktester"})


def _is_dummy_test_account(user_id: Optional[str], username: Optional[str] = None) -> bool:
    """Returns True for seeded/test fixtures or nil-UUID records that must never rank on Leaderboard."""
    uid = str(user_id or "").strip().lower()
    if uid.startswith(("mock_", "test_", "00000000-0000-0000-0000-")):
        return True
    uname = str(username or "").strip().lower()
    if uname in _DUMMY_TEST_USERNAMES:
        return True
    return False


def compute_unified_streak(
    profile: Optional[Dict[str, Any]],
    solve_rows: Optional[List[Dict[str, Any]]],
) -> Tuple[int, int, Optional[str]]:
    """
    Returns authoritative (effective_streak, max_streak, last_streak_date) using the exact same
    IST daily streak rules across Profile Stats, Settings, and Leaderboard.
    """
    prof = profile or {}
    rows = solve_rows or []
    stored_streak = int(prof.get("streak") or 0)
    last_date = prof.get("last_streak_date")
    stored_eff = get_effective_streak(stored_streak, last_date) if last_date is not None else 0

    ist_info = (
        compute_ist_streak_summary(rows)
        if rows
        else {"current_streak": 0, "max_streak": 0, "last_streak_date": None}
    )
    ist_curr = int(ist_info.get("current_streak") or 0)
    effective_streak = max(stored_eff, ist_curr) if rows else stored_eff

    resolved_last = last_date or ist_info.get("last_streak_date")
    if rows and ist_info.get("last_streak_date"):
        resolved_last = max(str(last_date or ""), str(ist_info["last_streak_date"]))

    activity = compute_activity_summary(rows) if rows else {"max_streak": 0}
    max_streak = max(
        int(activity.get("max_streak") or 0),
        int(ist_info.get("max_streak") or 0),
        int(prof.get("max_streak") or 0),
        effective_streak,
    )
    return effective_streak, max_streak, resolved_last


def _load_ranked_users_list() -> Tuple[List[Dict[str, Any]], bool]:
    """Loads ordered real user profiles from Supabase/SQLite with a bounded 45s TTL cache."""
    scope_key = _leaderboard_cache_scope_key()
    now = time.monotonic()
    with _LEADERBOARD_CACHE_LOCK:
        cached = _LEADERBOARD_RANKINGS_CACHE.get(scope_key)
        if cached and (now - cached[0]) < _LEADERBOARD_CACHE_TTL_SEC:
            return [dict(r) for r in cached[1]], True

    clean_rows: List[Dict[str, Any]] = []
    used_cloud = False

    if SUPABASE_URL and SUPABASE_KEY:
        try:
            use_srv = has_supabase_service_key()
            raw_rows = _supabase_get_profile_rows(
                {
                    "id": "not.like.mock_*",
                    "order": "score.desc,solves.desc,streak.desc",
                    "limit": "1000",
                },
                use_service_role=use_srv,
            )
            if raw_rows:
                used_cloud = True
                clean_rows = []
                for r in raw_rows:
                    if not r.get("id") or _is_dummy_test_account(r.get("id"), r.get("username")):
                        continue
                    r_full, r_handle = _resolve_profile_identity(r)
                    clean_rows.append(
                        {
                            "id": str(r["id"]),
                            "full_name": r_full,
                            "username": r_handle,
                            "score": int(r.get("score") or 0),
                            "streak": int(r.get("streak") or 0),
                            "max_streak": max(int(r.get("max_streak") or 0), int(r.get("streak") or 0)),
                            "last_streak_date": r.get("last_streak_date"),
                            "solves": int(r.get("solves") or 0),
                            "raw_tier": r.get("tier"),
                            "tier": compute_rank_tier(int(r.get("score") or 0), r.get("tier")),
                        }
                    )
        except Exception as exc:
            logger.warning("Supabase _load_ranked_users_list failed, falling back to SQLite: %s", exc)

    if not clean_rows and not used_cloud:
        conn = None
        try:
            conn = get_runtime_connection()
            rows = conn.execute(
                """
                SELECT id, username, full_name, score, streak, max_streak, last_streak_date, solves, tier
                FROM user_profiles
                WHERE id NOT LIKE 'mock\\_%' ESCAPE '\\'
                  AND id NOT LIKE 'test\\_%' ESCAPE '\\'
                  AND id NOT LIKE '00000000-0000-0000-0000-%'
                  AND LOWER(TRIM(COALESCE(username, ''))) NOT IN ('activitytester', 'consistencytester', 'streaktester')
                ORDER BY score DESC, solves DESC, streak DESC
                LIMIT 1000
                """
            ).fetchall()
            clean_rows = []
            for r in rows:
                if _is_dummy_test_account(r[0], r[1]):
                    continue
                r_full, r_handle = _resolve_profile_identity({"username": r[1], "full_name": r[2]})
                clean_rows.append(
                    {
                        "id": str(r[0]),
                        "full_name": r_full,
                        "username": r_handle,
                        "score": int(r[3] or 0),
                        "streak": int(r[4] or 0),
                        "max_streak": max(int(r[5] or 0), int(r[4] or 0)),
                        "last_streak_date": r[6],
                        "solves": int(r[7] or 0),
                        "raw_tier": r[8],
                        "tier": compute_rank_tier(int(r[3] or 0), r[8]),
                    }
                )
        except Exception as exc:
            logger.warning("SQLite _load_ranked_users_list failed: %s", exc)
        finally:
            if conn:
                conn.close()

    if clean_rows:
        user_ids = [r["id"] for r in clean_rows]
        agg_by_user = _aggregate_solve_metrics_by_user(user_ids)
        zero_xp_ids = [
            r["id"]
            for r in clean_rows
            if r["score"] == 0
            and agg_by_user.get(r["id"], {}).get("xp", 0) == 0
            and (r["solves"] > 0 or agg_by_user.get(r["id"], {}).get("total_solved", 0) > 0)
        ]
        if zero_xp_ids:
            sub_xp_by_user = _aggregate_passed_submission_xp_by_users(zero_xp_ids)
            for uid, sub_xp in sub_xp_by_user.items():
                if uid in agg_by_user and sub_xp > agg_by_user[uid]["xp"]:
                    agg_by_user[uid]["xp"] = sub_xp

        for r in clean_rows:
            uid = r["id"]
            agg = agg_by_user.get(uid)
            if agg:
                r["mode_counts"] = dict(agg["modes"])
                reconciled_xp = max(int(r["score"] or 0), int(agg.get("xp") or 0))
                reconciled_solves = max(int(r["solves"] or 0), int(agg.get("total_solved") or 0))
                r["score"] = reconciled_xp
                r["total_xp"] = reconciled_xp
                r["solves"] = reconciled_solves

                solve_ts_rows = agg.get("solve_rows") or []
                if solve_ts_rows or r.get("last_streak_date") is not None:
                    eff_streak, unified_max, _ = compute_unified_streak(r, solve_ts_rows)
                    r["streak"] = eff_streak
                    r["max_streak"] = unified_max
            else:
                r["mode_counts"] = {m: 0 for m in VALID_MODES}
                r["total_xp"] = int(r["score"] or 0)
                if r.get("last_streak_date") is not None:
                    r["streak"] = get_effective_streak(int(r["streak"] or 0), r.get("last_streak_date"))
            r["tier"] = compute_rank_tier(r["score"], r.pop("raw_tier", None))

    clean_rows.sort(
        key=lambda item: (
            -int(item.get("total_xp", item.get("score", 0)) or 0),
            -int(item.get("solves", 0) or 0),
            -int(item.get("streak", 0) or 0),
            str(item.get("username") or "").lower(),
        )
    )
    with _LEADERBOARD_CACHE_LOCK:
        _LEADERBOARD_RANKINGS_CACHE[scope_key] = (time.monotonic(), [dict(r) for r in clean_rows])
    return clean_rows, False


def _compute_user_global_rank(user_id: str, user_score: int) -> Tuple[int, int]:
    """Returns (1-based global rank, total ranked engineers) using cached rankings."""
    ranked_rows, _ = _load_ranked_users_list()
    if ranked_rows:
        for idx, r in enumerate(ranked_rows, start=1):
            if str(r.get("id")) == user_id:
                return idx, len(ranked_rows)
        higher = sum(1 for r in ranked_rows if int(r.get("score") or 0) > user_score)
        return higher + 1, max(len(ranked_rows), higher + 1)
    return 1, 1


def _make_initials(display_name: str) -> str:
    parts = [p for p in str(display_name or "").strip().split() if p]
    if not parts:
        return "LQ"
    return "".join(p[0] for p in parts[:2]).upper()[:2] or "LQ"


def fetch_public_profile_by_username(username: str) -> Optional[Dict[str, Any]]:
    """
    Safely looks up a public developer profile by username (PostgREST-injection safe)
    and returns strictly non-PII public stats, heatmap activity, and recent solves.
    """
    clean_name = re.sub(r"[\x00-\x1f\x7f,*()%\"'\\;]", "", str(username or "")).strip()[:64]
    if not clean_name or is_valid_user_id(clean_name):
        # Preserve handle lookup behavior cleanly while allowing _lookup_public_user_row reuse
        if not clean_name:
            return None

    matched_row = _lookup_public_user_row(clean_name)
    if not matched_row:
        return None

    uid = str(matched_row.get("id") or "")
    streak_val = int(matched_row.get("streak") or 0)

    solve_rows = fetch_user_solve_history(uid, limit=1000) if is_valid_user_id(uid) else []
    score_val, total_solved = reconcile_user_xp_and_solves(
        user_id=uid,
        profile=matched_row,
        solve_rows=solve_rows,
        persist_if_drifted=True,
    )
    tier_label = compute_rank_tier(score_val, matched_row.get("tier"))
    activity = compute_activity_summary(solve_rows)
    ist_streak = compute_ist_streak_summary(solve_rows)
    recent_enriched = _enrich_recent_solves_metadata(solve_rows[:20])

    effective_streak, unified_max, _ = compute_unified_streak(matched_row, solve_rows)

    # Strictly return non-PII public fields (NEVER id, user_id, or email)
    resolved_full, resolved_handle = _resolve_profile_identity(matched_row, fallback_name=clean_name)
    return {
        "full_name": resolved_full,
        "display_name": resolved_full,
        "username": resolved_handle,
        "tier": tier_label,
        "score": score_val,
        "total_xp": score_val,
        "solves": total_solved,
        "total_solved": total_solved,
        "streak": effective_streak,
        "current_streak": effective_streak,
        "max_streak": unified_max,
        "total_active_days": activity["total_active_days"],
        "daily_activity": activity["daily_activity"],
        "solve_dates": activity["solve_dates"],
        "recent_solves": recent_enriched,
    }


def fetch_public_profile_dossier(identifier: str) -> Optional[Dict[str, Any]]:
    """
    Returns a bundled Codeforces-style read-only public dossier for a user (UUID or username).
    Strictly strips PII (email, auth tokens, settings) and submitted source code/patches.
    """
    matched_row = _lookup_public_user_row(identifier)
    if not matched_row:
        return None

    uid = str(matched_row.get("id") or "")
    display_name, handle = _resolve_profile_identity(matched_row)
    streak_val = int(matched_row.get("streak") or 0)

    solve_rows = fetch_user_solve_history(uid, limit=2000) if is_valid_user_id(uid) else []
    score_val, reconciled_solves = reconcile_user_xp_and_solves(
        user_id=uid,
        profile=matched_row,
        solve_rows=solve_rows,
        persist_if_drifted=True,
    )
    tier_label = compute_rank_tier(score_val, matched_row.get("tier"))

    rank_pos, total_ranked = _compute_user_global_rank(uid, score_val)
    activity = compute_activity_summary(solve_rows)
    ist_streak = compute_ist_streak_summary(solve_rows)

    effective_streak, best_streak, _ = compute_unified_streak(matched_row, solve_rows)

    # Use in-memory cached catalog snapshots across all 3 modes
    problem_meta: Dict[Tuple[str, int], Dict[str, Any]] = {}
    diff_totals: Dict[str, int] = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    total_problems = 0

    for catalog_mode, count_for_totals in (
        ("practice", True),
        ("interview", False),
        ("real_world", False),
    ):
        try:
            snap = get_cached_catalog_snapshot(catalog_mode)
            for pid, entry in snap["by_id"].items():
                problem_meta[(catalog_mode, pid)] = {
                    "title": entry["title"],
                    "difficulty": entry["difficulty"],
                    "category": entry["category"],
                    "tags": list(entry["clean_tags"]),
                }
            if count_for_totals:
                diff_totals = dict(snap["title_diff_totals"])
                total_problems = sum(diff_totals.values())
        except Exception as exc:
            logger.warning("Catalog %s load for public dossier failed: %s", catalog_mode, exc)

    # Deduplicate user solves by (mode, problem_id) preserving latest timestamp
    dedup_solves: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[str, int]] = set()
    for row in solve_rows:
        if row.get("problem_id") is None:
            continue
        pid = int(row["problem_id"])
        row_mode = normalize_mode(row.get("mode"))
        if (row_mode, pid) in seen_pairs:
            continue
        seen_pairs.add((row_mode, pid))
        dedup_solves.append({**row, "mode": row_mode})

    diff_solved: Dict[str, int] = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    cat_counts: Dict[str, int] = {}
    tag_counts: Dict[str, int] = {}
    solved_challenges: List[Dict[str, Any]] = []
    earliest_ts: Optional[str] = None

    for row in dedup_solves:
        pid = int(row["problem_id"])
        row_mode = normalize_mode(row.get("mode"))
        solved_at = row.get("solved_at")
        if solved_at and (earliest_ts is None or str(solved_at) < str(earliest_ts)):
            earliest_ts = str(solved_at)

        meta = problem_meta.get((row_mode, pid))
        if not meta and pid >= AI_PROBLEM_ID_THRESHOLD:
            ai_prob = _fetch_supabase_ai_problem_by_id(pid)
            if ai_prob:
                norm_d = normalize_difficulty_label(ai_prob.get("difficulty"), default="Medium")
                raw_ai_tags = ai_prob.get("tags") or []
                meta = {
                    "title": str(ai_prob.get("title") or f"Challenge #{pid}"),
                    "difficulty": norm_d,
                    "category": str(ai_prob.get("category") or "Algorithms"),
                    "tags": [str(t).strip().lstrip("#") for t in raw_ai_tags if str(t).strip()]
                    if isinstance(raw_ai_tags, list)
                    else [],
                }

        title_val = meta["title"] if meta else f"Challenge #{pid}"
        diff_val = meta["difficulty"] if meta else "Medium"
        cat_val = meta["category"] if meta else "General"
        tags_val = meta.get("tags", []) if meta else []

        if diff_val in diff_solved:
            diff_solved[diff_val] += 1
        cat_counts[cat_val] = cat_counts.get(cat_val, 0) + 1
        for tg in tags_val:
            tag_counts[tg] = tag_counts.get(tg, 0) + 1

        # Strict public metadata only: NO user_code, buggy_code, test_cases, or email
        solved_challenges.append({
            "id": pid,
            "mode": row_mode,
            "title": title_val,
            "category": cat_val,
            "difficulty": diff_val,
            "solved_at": solved_at,
        })

    # 12-week (84-day) IST rolling activity heatmap
    ist_day_counts: Dict[str, int] = {}
    for row in solve_rows:
        day_key = _to_ist_date_from_ts(row.get("solved_at"))
        if day_key:
            ist_day_counts[day_key] = ist_day_counts.get(day_key, 0) + 1

    today_ist_str, _ = get_ist_today_yesterday()
    today_ist_date = datetime.strptime(today_ist_str, "%Y-%m-%d").date()
    start_84_date = today_ist_date - timedelta(days=83)
    activity_days: List[Dict[str, Any]] = []
    total_84d = 0
    for offset in range(84):
        d_str = (start_84_date + timedelta(days=offset)).isoformat()
        cnt = int(ist_day_counts.get(d_str, 0))
        total_84d += cnt
        activity_days.append({"date": d_str, "count": cnt})

    top_categories = [
        {"name": name, "count": cnt}
        for name, cnt in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]
    top_tags = [
        {"name": name, "count": cnt}
        for name, cnt in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]

    return {
        "profile": {
            "full_name": display_name,
            "display_name": display_name,
            "username": handle,
            "initials": _make_initials(display_name),
            "rank": rank_pos,
            "total_ranked": total_ranked,
            "tier": tier_label,
            "score": score_val,
            "total_xp": score_val,
            "current_streak": effective_streak,
            "best_streak": best_streak,
            "max_streak": best_streak,
            "solved_count": max(reconciled_solves, len(solved_challenges)),
            "total_problems": total_problems,
            "member_since": earliest_ts,
        },
        "breakdown": {
            "difficulty": {
                "Very Easy": {"solved": diff_solved["Very Easy"], "total": diff_totals["Very Easy"]},
                "Easy": {"solved": diff_solved["Easy"], "total": diff_totals["Easy"]},
                "Medium": {"solved": diff_solved["Medium"], "total": diff_totals["Medium"]},
                "Hard": {"solved": diff_solved["Hard"], "total": diff_totals["Hard"]},
            },
            "categories": top_categories,
            "tags": top_tags,
        },
        "solve_dates": activity["solve_dates"],
        "activity": {
            "weeks": 12,
            "total_solves": total_84d,
            "velocity_per_week": round(total_84d / 12.0, 1),
            "days": activity_days,
        },
        "solved_challenges": solved_challenges,
    }


def _upsert_supabase_profile(profile: Dict[str, Any], access_token: Optional[str] = None) -> bool:
    """Server-only Supabase profile write using SUPABASE_SERVICE_ROLE_KEY (never client JWTs)."""
    if not has_supabase_service_key():
        return False
    if _is_dummy_test_account(profile.get("id"), profile.get("username")):
        return False
    try:
        safe_streak = int(profile["streak"])
        safe_max_streak = max(int(profile.get("max_streak") or 0), safe_streak)
        safe_full, safe_handle = _resolve_profile_identity(profile)
        base_payload: Dict[str, Any] = {
            "id": profile["id"],
            "username": safe_handle if safe_handle is not None else _sanitize_username(safe_full),
            "streak": safe_streak,
            "score": int(profile["score"]),
            "solves": int(profile["solves"]),
            "tier": profile.get("tier", "free"),
            "last_active": datetime.now(timezone.utc).isoformat(),
        }
        full_payload: Dict[str, Any] = {
            **base_payload,
            "full_name": safe_full,
            "username": safe_handle,
            "max_streak": safe_max_streak,
        }
        if profile.get("last_streak_date"):
            full_payload["last_streak_date"] = profile["last_streak_date"]

        headers = _supabase_headers(
            prefer="resolution=merge-duplicates,return=minimal",
            use_service_role=True,
        )
        candidates = [full_payload]
        if "last_streak_date" in full_payload:
            candidates.append({**base_payload, "full_name": safe_full, "username": safe_handle, "max_streak": safe_max_streak})
        candidates.append({**base_payload, "max_streak": safe_max_streak})
        candidates.append(base_payload)

        last_400_text = ""
        for payload in candidates:
            resp = _SUPABASE_HTTP.post(
                "/rest/v1/user_profiles",
                params={"on_conflict": "id"},
                json=payload,
                headers=headers,
            )
            if resp.status_code in (200, 201, 204):
                return True
            if resp.status_code != 400:
                logger.warning(
                    "Supabase user_profiles upsert returned HTTP %s: %s",
                    resp.status_code,
                    (resp.text or "")[:200],
                )
                return False
            last_400_text = (resp.text or "")[:200]
        logger.warning("Supabase user_profiles upsert failed across all schema fallbacks (HTTP 400): %s", last_400_text)
        return False
    except Exception as exc:
        logger.warning("Supabase profile upsert failed: %s", exc)
        return False


def _upsert_sqlite_profile(profile: Dict[str, Any]) -> None:
    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        safe_full, safe_handle = _resolve_profile_identity(profile)
        cursor.execute("""
            INSERT INTO user_profiles (id, full_name, username, streak, max_streak, last_streak_date, score, solves, tier, last_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(id) DO UPDATE SET
                full_name = CASE WHEN COALESCE(TRIM(user_profiles.full_name), '') != '' THEN user_profiles.full_name ELSE excluded.full_name END,
                username = CASE WHEN COALESCE(TRIM(COALESCE(user_profiles.username, '')), '') != '' THEN user_profiles.username ELSE excluded.username END,
                streak = excluded.streak,
                max_streak = MAX(COALESCE(user_profiles.max_streak, 0), COALESCE(excluded.max_streak, 0)),
                last_streak_date = COALESCE(excluded.last_streak_date, user_profiles.last_streak_date),
                score = excluded.score,
                solves = excluded.solves,
                tier = excluded.tier,
                last_active = CURRENT_TIMESTAMP
        """, (
            profile["id"],
            safe_full,
            safe_handle,
            int(profile["streak"]),
            int(profile.get("max_streak") or profile["streak"] or 0),
            profile.get("last_streak_date"),
            int(profile["score"]),
            int(profile["solves"]),
            profile.get("tier", "free"),
        ))
        conn.commit()
    except Exception as db_err:
        logger.warning("SQLite profile sync error: %s", db_err)
    finally:
        if conn:
            conn.close()


def _get_previous_solve(
    user_id: str,
    problem_id: int,
    access_token: Optional[str] = None,
    mode: str = "practice",
) -> Optional[Tuple[int, str]]:
    """Checks permanent solve existence for (user_id, mode, problem_id) in Supabase or runtime SQLite."""
    if not is_valid_user_id(user_id):
        return None
    norm_mode = normalize_mode(mode)

    if SUPABASE_URL and SUPABASE_KEY:
        try:
            use_srv = has_supabase_service_key()
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_solves",
                params={
                    "user_id": f"eq.{user_id}",
                    "mode": f"eq.{norm_mode}",
                    "problem_id": f"eq.{int(problem_id)}",
                    "select": "best_points,best_grade",
                    "limit": "1",
                },
                headers=_supabase_headers(
                    access_token=None if use_srv else access_token,
                    use_service_role=use_srv or not bool(access_token),
                ),
            )
            if resp.status_code == 400 and norm_mode == "practice":
                # Legacy Supabase schema fallback when user_solves lacks mode column
                resp = _SUPABASE_HTTP.get(
                    "/rest/v1/user_solves",
                    params={
                        "user_id": f"eq.{user_id}",
                        "problem_id": f"eq.{int(problem_id)}",
                        "select": "best_points,best_grade",
                        "limit": "1",
                    },
                    headers=_supabase_headers(
                        access_token=None if use_srv else access_token,
                        use_service_role=use_srv or not bool(access_token),
                    ),
                )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    r = rows[0]
                    return int(r.get("best_points") or 0), str(r.get("best_grade") or "Refactor")
                if isinstance(rows, list) and use_srv:
                    # Also check local runtime SQLite mirror below before declaring unsolved
                    pass
            else:
                logger.warning(
                    "Supabase _get_previous_solve HTTP %s: %s",
                    resp.status_code,
                    (resp.text or "")[:200],
                )
        except Exception as exc:
            logger.warning("Supabase _get_previous_solve failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT best_points, best_grade FROM user_solves WHERE user_id = ? AND COALESCE(mode, 'practice') = ? AND problem_id = ?",
            (user_id, norm_mode, int(problem_id)),
        )
        row = cursor.fetchone()
        if row:
            return int(row[0] or 0), str(row[1] or "Refactor")
    except Exception as exc:
        logger.warning("SQLite _get_previous_solve failed: %s", exc)
    finally:
        if conn:
            conn.close()
    return None


def _save_problem_solve(
    user_id: str,
    problem_id: int,
    best_points: int,
    best_grade: str,
    access_token: Optional[str] = None,
    mode: str = "practice",
) -> Optional[bool]:
    """
    Atomically claims a solve row using INSERT ... ON CONFLICT DO NOTHING (user_id, mode, problem_id)
    in Supabase (when service_role is configured) and local SQLite runtime_state.db.
    Returns True if a brand-new row was inserted, False if already solved (conflict/duplicate).
    """
    if not is_valid_user_id(user_id):
        return False
    norm_mode = normalize_mode(mode)
    supa_inserted: Optional[bool] = None

    if has_supabase_service_key():
        try:
            resp = _SUPABASE_HTTP.post(
                "/rest/v1/user_solves",
                params={"on_conflict": "user_id,mode,problem_id"},
                json={
                    "user_id": user_id,
                    "mode": norm_mode,
                    "problem_id": int(problem_id),
                    "best_points": int(best_points),
                    "best_grade": best_grade,
                    "solved_at": datetime.now(timezone.utc).isoformat(),
                },
                headers=_supabase_headers(
                    prefer="resolution=ignore-duplicates,return=representation",
                    use_service_role=True,
                ),
            )
            if resp.status_code == 400 and norm_mode == "practice":
                # Fallback if Supabase table still uses (user_id, problem_id) constraint
                resp = _SUPABASE_HTTP.post(
                    "/rest/v1/user_solves",
                    params={"on_conflict": "user_id,problem_id"},
                    json={
                        "user_id": user_id,
                        "problem_id": int(problem_id),
                        "best_points": int(best_points),
                        "best_grade": best_grade,
                        "solved_at": datetime.now(timezone.utc).isoformat(),
                    },
                    headers=_supabase_headers(
                        prefer="resolution=ignore-duplicates,return=representation",
                        use_service_role=True,
                    ),
                )
            if resp.status_code in (200, 201):
                rows = resp.json()
                if isinstance(rows, list):
                    supa_inserted = len(rows) > 0
                else:
                    supa_inserted = True
            elif resp.status_code == 409:
                supa_inserted = False
            elif resp.status_code != 204:
                logger.warning(
                    "Supabase _save_problem_solve HTTP %s: %s",
                    resp.status_code,
                    (resp.text or "")[:200],
                )
        except Exception as exc:
            logger.warning("Supabase _save_problem_solve failed: %s", exc)

    if supa_inserted is False:
        return False

    sqlite_inserted: Optional[bool] = None
    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO user_solves (user_id, mode, problem_id, best_points, best_grade, solved_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (user_id, norm_mode, int(problem_id), int(best_points), best_grade),
        )
        conn.commit()
        sqlite_inserted = cursor.rowcount > 0
    except Exception as exc:
        logger.warning("SQLite _save_problem_solve failed: %s", exc)
    finally:
        if conn:
            conn.close()

    if supa_inserted is True:
        return True
    return sqlite_inserted


@contextlib.contextmanager
def acquire_user_submit_lock(user_id: str):
    """Acquires a per-user re-entrant lock from a bounded LRU pool to prevent double-submit races."""
    key = str(user_id or "").strip() or "__anon__"
    with _USER_SUBMIT_LOCKS_GUARD:
        entry = _USER_SUBMIT_LOCKS.get(key)
        if entry is None:
            while len(_USER_SUBMIT_LOCKS) >= _USER_SUBMIT_LOCK_MAX_ENTRIES:
                evict_key = next((k for k, v in _USER_SUBMIT_LOCKS.items() if v[1] <= 0), None)
                if evict_key is None:
                    break
                _USER_SUBMIT_LOCKS.pop(evict_key, None)
            entry = [threading.RLock(), 0]
            _USER_SUBMIT_LOCKS[key] = entry
        else:
            _USER_SUBMIT_LOCKS.move_to_end(key)
        entry[1] += 1
        user_lock = entry[0]

    user_lock.acquire()
    try:
        yield
    finally:
        user_lock.release()
        with _USER_SUBMIT_LOCKS_GUARD:
            cur = _USER_SUBMIT_LOCKS.get(key)
            if cur is not None:
                cur[1] = max(0, cur[1] - 1)


def record_user_solve(
    user_id: str,
    username: Optional[str],
    time_seconds: int = 0,
    access_token: Optional[str] = None,
    multiplier: float = 1.0,
    problem_id: Optional[int] = None,
    patch_grade: Optional[str] = None,
    daily_multiplier: int = 1,
    mode: str = "practice",
) -> Optional[Dict[str, Any]]:
    """Awards XP idempotently for (user_id, mode, problem_id); re-solves award 0 duplicate XP."""
    if not is_valid_user_id(user_id):
        return None
    norm_mode = normalize_mode(mode)
    clean_name = _sanitize_username(username)

    with acquire_user_submit_lock(user_id):
        existing = fetch_user_profile(user_id, access_token=access_token)

        curr_streak = existing["streak"] if existing else 0
        stored_score = int(existing.get("score") or 0) if existing else 0
        stored_solves = int(existing.get("solves") or 0) if existing else 0
        curr_tier = existing["tier"] if existing else "free"
        curr_max_streak = max(int(existing.get("max_streak") or 0), int(curr_streak or 0)) if existing else 0

        hist_rows: Optional[List[Dict[str, Any]]] = None
        if existing and existing.get("last_streak_date"):
            prev_last_date = existing.get("last_streak_date")
            prev_effective_streak = get_effective_streak(curr_streak, prev_last_date)
        else:
            hist_rows = fetch_user_solve_history(user_id, access_token=access_token, limit=500)
            ist_info = compute_ist_streak_summary(hist_rows)
            prev_last_date = ist_info["last_streak_date"]
            prev_effective_streak = ist_info["current_streak"]
            curr_max_streak = max(curr_max_streak, int(ist_info["max_streak"] or 0))

        # Reconcile prior active IST streak if stored streak drifted to 0 despite solve history
        if prev_effective_streak == 0 and curr_streak == 0 and stored_score == 0:
            if hist_rows is None:
                hist_rows = fetch_user_solve_history(user_id, access_token=access_token, limit=2000)
            if hist_rows:
                unified_eff, unified_max, unified_last = compute_unified_streak(existing, hist_rows)
                prev_effective_streak = max(prev_effective_streak, unified_eff)
                curr_max_streak = max(curr_max_streak, unified_max)
                prev_last_date = prev_last_date or unified_last

        new_streak, new_max_streak, new_last_streak_date = compute_next_daily_streak(
            stored_streak=prev_effective_streak,
            last_streak_date=prev_last_date,
            max_streak=curr_max_streak,
        )

        grade_label = patch_grade or "Refactor"
        prev_solve = None
        if problem_id is not None:
            try:
                prev_solve = _get_previous_solve(user_id, problem_id, access_token=access_token, mode=norm_mode)
            except TypeError:
                prev_solve = _get_previous_solve(user_id, problem_id, access_token=access_token)

        # Heal drifted score/solves from authoritative solves/submissions before awarding or preserving total XP
        if stored_score == 0 or (prev_solve is not None and int(prev_solve[0] or 0) > stored_score):
            if hist_rows is None:
                hist_rows = fetch_user_solve_history(user_id, access_token=access_token, limit=2000)
            curr_score, curr_solves = reconcile_user_xp_and_solves(
                user_id=user_id,
                profile=existing,
                solve_rows=hist_rows,
                persist_if_drifted=False,
            )
        else:
            curr_score = stored_score
            curr_solves = stored_solves

        already_solved = prev_solve is not None
        upgraded_grade = False
        safe_daily_mult = 2 if int(daily_multiplier or 1) == 2 else 1

        if not already_solved:
            candidate_points = calculate_solve_points(
                next_streak=new_streak,
                time_seconds=time_seconds,
                multiplier=multiplier,
            ) * safe_daily_mult
            inserted_new: Optional[bool] = True
            if problem_id is not None:
                try:
                    inserted_new = _save_problem_solve(
                        user_id,
                        problem_id,
                        candidate_points,
                        grade_label,
                        access_token=access_token,
                        mode=norm_mode,
                    )
                except TypeError:
                    inserted_new = _save_problem_solve(
                        user_id,
                        problem_id,
                        candidate_points,
                        grade_label,
                        access_token=access_token,
                    )
            if inserted_new is False:
                already_solved = True
            else:
                points_earned = candidate_points
                new_solves = curr_solves + 1
                new_score = curr_score + points_earned

        if already_solved:
            # Strict XP & streak idempotency: re-solving the same (user_id, mode, problem_id)
            # awards 0 XP and leaves solves and streak unchanged.
            points_earned = 0
            new_solves = curr_solves
            new_score = curr_score
            new_streak = curr_streak
            new_max_streak = curr_max_streak
            new_last_streak_date = existing.get("last_streak_date") if existing else prev_last_date

        resolved_full, resolved_handle = _resolve_profile_identity(existing, fallback_name=clean_name)
        updated_profile = {
            "id": user_id,
            "full_name": resolved_full,
            "username": resolved_handle if existing else _extract_valid_handle(clean_name),
            "streak": new_streak,
            "current_streak": new_streak,
            "max_streak": new_max_streak,
            "last_streak_date": new_last_streak_date,
            "score": new_score,
            "total_xp": new_score,
            "solves": new_solves,
            "total_solved": new_solves,
            "tier": curr_tier,
            "points_earned": points_earned,
            "already_solved": already_solved,
            "upgraded_grade": upgraded_grade,
        }

        if (
            points_earned > 0
            or not already_solved
            or new_streak != curr_streak
            or new_max_streak != curr_max_streak
            or new_score != stored_score
            or new_solves != stored_solves
        ):
            _upsert_sqlite_profile(updated_profile)
            cloud_ok = _upsert_supabase_profile(updated_profile)
            updated_profile["cloud_synced"] = cloud_ok
            invalidate_leaderboard_cache()
        else:
            updated_profile["cloud_synced"] = True

        return updated_profile


def record_unranked_ai_solve(
    user_id: str,
    username: Optional[str],
    access_token: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Unranked AI Mode pass handler:
    - Awards 0 XP and NEVER increments user_profiles.score or user_profiles.solves.
    - Updates current streak, max_streak, last_streak_date, and last_active once per IST day.
    - Never writes to ranked user_solves.
    """
    if not is_valid_user_id(user_id):
        return None
    clean_name = _sanitize_username(username)

    with acquire_user_submit_lock(user_id):
        existing = fetch_user_profile(user_id, access_token=access_token)
        curr_streak = int(existing.get("streak") or 0) if existing else 0
        curr_score = int(existing.get("score") or 0) if existing else 0
        curr_solves = int(existing.get("solves") or 0) if existing else 0
        curr_tier = existing.get("tier", "free") if existing else "free"
        curr_max_streak = max(int(existing.get("max_streak") or 0), curr_streak) if existing else 0

        if existing and existing.get("last_streak_date"):
            prev_last_date = existing.get("last_streak_date")
            prev_effective_streak = get_effective_streak(curr_streak, prev_last_date)
        else:
            hist_rows = fetch_user_solve_history(user_id, access_token=access_token, limit=500)
            ist_info = compute_ist_streak_summary(hist_rows)
            prev_last_date = ist_info["last_streak_date"]
            prev_effective_streak = ist_info["current_streak"]
            curr_max_streak = max(curr_max_streak, int(ist_info["max_streak"] or 0))

        new_streak, new_max_streak, new_last_streak_date = compute_next_daily_streak(
            stored_streak=prev_effective_streak,
            last_streak_date=prev_last_date,
            max_streak=curr_max_streak,
        )

        resolved_full, resolved_handle = _resolve_profile_identity(existing, fallback_name=clean_name)
        updated_profile = {
            "id": user_id,
            "full_name": resolved_full,
            "username": resolved_handle if existing else _extract_valid_handle(clean_name),
            "streak": new_streak,
            "current_streak": new_streak,
            "max_streak": new_max_streak,
            "last_streak_date": new_last_streak_date,
            "score": curr_score,
            "total_xp": curr_score,
            "solves": curr_solves,
            "total_solved": curr_solves,
            "tier": curr_tier,
            "points_earned": 0,
            "already_solved": False,
            "is_ai_problem": True,
            "unranked": True,
            "upgraded_grade": False,
        }

        if (
            not existing
            or new_streak != curr_streak
            or new_max_streak != curr_max_streak
            or new_last_streak_date != prev_last_date
        ):
            _upsert_sqlite_profile(updated_profile)
            cloud_ok = _upsert_supabase_profile(updated_profile)
            updated_profile["cloud_synced"] = cloud_ok
            invalidate_leaderboard_cache()
        else:
            updated_profile["cloud_synced"] = True

        return updated_profile


def reset_user_streak(
    user_id: str,
    username: Optional[str] = None,
    access_token: Optional[str] = None,
) -> None:
    if not is_valid_user_id(user_id):
        return

    existing = fetch_user_profile(user_id, access_token=access_token)
    if not existing or existing["streak"] == 0:
        return

    resolved_full, resolved_handle = _resolve_profile_identity(existing, fallback_name=username)
    updated_profile = {
        "id": user_id,
        "full_name": resolved_full,
        "username": resolved_handle,
        "streak": 0,
        "max_streak": max(int(existing.get("max_streak") or 0), int(existing.get("streak") or 0)),
        "last_streak_date": existing.get("last_streak_date"),
        "score": existing["score"],
        "solves": existing["solves"],
        "tier": existing.get("tier", "free"),
    }
    _upsert_sqlite_profile(updated_profile)
    _upsert_supabase_profile(updated_profile, access_token=access_token)
    invalidate_leaderboard_cache()


def fetch_top_leaderboard(limit: int = 10) -> List[Dict[str, Any]]:
    page = fetch_leaderboard_page(limit=limit, offset=0)
    return page.get("leaderboard", [])


def _is_missing_supabase_table(status_code: int, body_text: str, table_name: str) -> bool:
    if status_code == 404:
        return True
    lowered = (body_text or "").lower()
    return "pgrst205" in lowered or (
        table_name in lowered and ("does not exist" in lowered or "could not find the table" in lowered)
    )


def _fetch_catalog_problem_meta(problem_id: int, mode: str = "practice") -> Dict[str, str]:
    pid = int(problem_id)
    norm_mode = normalize_mode(mode)
    if pid >= AI_PROBLEM_ID_THRESHOLD:
        prob = _fetch_supabase_ai_problem_by_id(pid)
        if prob:
            return {
                "title": str(prob.get("title") or f"Challenge #{pid}"),
                "difficulty": normalize_difficulty_label(prob.get("difficulty"), default="Medium"),
                "category": str(prob.get("category") or "Algorithms"),
            }
    try:
        entry = get_cached_catalog_snapshot(norm_mode)["by_id"].get(pid)
        if entry:
            return {
                "title": entry["title"],
                "difficulty": entry["difficulty"],
                "category": entry["category"],
            }
    except Exception as exc:
        logger.debug("Catalog meta lookup failed for %s (%s): %s", pid, norm_mode, exc)
    return {"title": f"Challenge #{pid}", "difficulty": "Medium", "category": "General"}


def record_submission_log(
    user_id: str,
    mode: str,
    problem_id: int,
    language: str,
    status: str,
    elapsed_seconds: int = 0,
    xp_awarded: int = 0,
    patch_grade: Optional[str] = None,
    session_id: Optional[str] = None,
    problem_title: Optional[str] = None,
    difficulty: Optional[str] = None,
) -> Dict[str, Any]:
    """Logs every authenticated solve/fail/rejected/timed_out attempt strictly server-side."""
    global _SUPABASE_SUBMISSIONS_DISABLED
    raw_mode_low = str(mode or "").strip().lower()
    is_ai = is_unranked_ai_entry(raw_mode_low, problem_id)
    norm_mode = "ai" if is_ai else normalize_mode(mode)
    sub_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    meta = (
        {"title": problem_title, "difficulty": normalize_difficulty_label(difficulty)}
        if problem_title and difficulty
        else _fetch_catalog_problem_meta(int(problem_id), "practice" if is_ai else norm_mode)
    )
    entry = {
        "id": sub_id,
        "user_id": user_id,
        "mode": norm_mode,
        "problem_id": int(problem_id),
        "problem_title": str(meta["title"]),
        "difficulty": normalize_difficulty_label(meta["difficulty"], default="Medium"),
        "language": str(language or "python").strip().lower(),
        "status": str(status or "failed"),
        "elapsed_seconds": max(0, int(elapsed_seconds or 0)),
        "xp_awarded": 0 if is_ai else max(0, int(xp_awarded or 0)),
        "patch_grade": patch_grade,
        "session_id": session_id,
        "created_at": now_iso,
    }

    if is_valid_user_id(user_id):
        conn = None
        try:
            conn = get_runtime_connection()
            conn.execute(
                """
                INSERT INTO user_submissions (
                    id, user_id, mode, problem_id, problem_title, difficulty, language,
                    status, elapsed_seconds, xp_awarded, patch_grade, session_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["id"],
                    entry["user_id"],
                    entry["mode"],
                    entry["problem_id"],
                    entry["problem_title"],
                    entry["difficulty"],
                    entry["language"],
                    entry["status"],
                    entry["elapsed_seconds"],
                    entry["xp_awarded"],
                    entry["patch_grade"],
                    entry["session_id"],
                    entry["created_at"],
                ),
            )
            conn.commit()
        except Exception as exc:
            logger.warning("SQLite record_submission_log failed: %s", exc)
        finally:
            if conn:
                conn.close()

        if (
            not _SUPABASE_SUBMISSIONS_DISABLED
            and SUPABASE_URL
            and SUPABASE_KEY
            and has_supabase_service_key()
        ):
            try:
                resp = _SUPABASE_HTTP.post(
                    "/rest/v1/user_submissions",
                    headers=_supabase_headers(prefer="return=minimal", use_service_role=True),
                    json=entry,
                )
                if resp.status_code not in (200, 201, 204):
                    if _is_missing_supabase_table(resp.status_code, resp.text, "user_submissions"):
                        _SUPABASE_SUBMISSIONS_DISABLED = True
                        logger.warning("Supabase user_submissions table unavailable (HTTP %s); disabling cloud submission writes.", resp.status_code)
                    else:
                        logger.warning("Supabase record_submission_log returned HTTP %s", resp.status_code)
            except Exception as exc:
                logger.warning("Supabase record_submission_log failed (%s): %s", type(exc).__name__, exc)
    return entry


def fetch_user_submissions(user_id: str, limit: int = 30) -> List[Dict[str, Any]]:
    global _SUPABASE_SUBMISSIONS_DISABLED
    if not is_valid_user_id(user_id):
        return []
    safe_limit = min(200, max(1, int(limit)))

    if (
        not _SUPABASE_SUBMISSIONS_DISABLED
        and SUPABASE_URL
        and SUPABASE_KEY
        and has_supabase_service_key()
    ):
        try:
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_submissions",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "id,mode,problem_id,problem_title,difficulty,language,status,elapsed_seconds,xp_awarded,patch_grade,created_at",
                    "order": "created_at.desc",
                    "limit": str(safe_limit),
                },
                headers=_supabase_headers(use_service_role=True),
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    return [
                        {
                            "id": r.get("id"),
                            "mode": "ai" if is_unranked_ai_entry(r.get("mode"), r.get("problem_id")) else normalize_mode(r.get("mode")),
                            "problem_id": int(r.get("problem_id") or 0),
                            "problem_title": str(r.get("problem_title") or f"Challenge #{r.get('problem_id')}"),
                            "difficulty": normalize_difficulty_label(r.get("difficulty")),
                            "language": str(r.get("language") or "python"),
                            "status": str(r.get("status") or "failed"),
                            "elapsed_seconds": int(r.get("elapsed_seconds") or 0),
                            "xp_awarded": int(r.get("xp_awarded") or 0),
                            "patch_grade": r.get("patch_grade"),
                            "created_at": _normalize_iso_utc(r.get("created_at")),
                        }
                        for r in rows
                    ]
            elif _is_missing_supabase_table(resp.status_code, resp.text, "user_submissions"):
                _SUPABASE_SUBMISSIONS_DISABLED = True
                logger.warning("Supabase user_submissions table unavailable (HTTP %s); falling back to SQLite.", resp.status_code)
            else:
                logger.warning("Supabase fetch_user_submissions returned HTTP %s", resp.status_code)
        except Exception as exc:
            logger.warning("Supabase fetch_user_submissions failed (%s): %s", type(exc).__name__, exc)

    conn = None
    try:
        conn = get_runtime_connection()
        rows = conn.execute(
            """
            SELECT id, mode, problem_id, problem_title, difficulty, language, status,
                   elapsed_seconds, xp_awarded, patch_grade, created_at
            FROM user_submissions
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, safe_limit),
        ).fetchall()
        return [
            {
                "id": r[0],
                "mode": "ai" if is_unranked_ai_entry(r[1], r[2]) else normalize_mode(r[1]),
                "problem_id": int(r[2] or 0),
                "problem_title": str(r[3] or f"Challenge #{r[2]}"),
                "difficulty": normalize_difficulty_label(r[4]),
                "language": str(r[5] or "python"),
                "status": str(r[6] or "failed"),
                "elapsed_seconds": int(r[7] or 0),
                "xp_awarded": int(r[8] or 0),
                "patch_grade": r[9],
                "created_at": _normalize_iso_utc(r[10]),
            }
            for r in rows
        ]
    except Exception as exc:
        logger.warning("SQLite fetch_user_submissions failed: %s", exc)
        return []
    finally:
        if conn:
            conn.close()


def _fetch_passed_submission_xp_rows(user_id: str, limit: int = 2000) -> List[Dict[str, Any]]:
    """Fetches passed submission XP entries for a single user (used when reconciling drifted profile scores)."""
    global _SUPABASE_SUBMISSIONS_DISABLED
    if not is_valid_user_id(user_id):
        return []
    safe_limit = min(2000, max(1, int(limit)))

    if (
        not _SUPABASE_SUBMISSIONS_DISABLED
        and SUPABASE_URL
        and SUPABASE_KEY
        and has_supabase_service_key()
    ):
        try:
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_submissions",
                params={
                    "user_id": f"eq.{user_id}",
                    "status": "eq.passed",
                    "xp_awarded": "gt.0",
                    "select": "mode,problem_id,xp_awarded,grade,created_at",
                    "order": "created_at.desc",
                    "limit": str(safe_limit),
                },
                headers=_supabase_headers(use_service_role=True),
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    return [
                        {
                            "mode": normalize_mode(r.get("mode")),
                            "problem_id": int(r.get("problem_id") or 0),
                            "status": "passed",
                            "xp_awarded": int(r.get("xp_awarded") or 0),
                            "grade": str(r.get("grade") or "Surgical"),
                            "created_at": _normalize_iso_utc(r.get("created_at")),
                        }
                        for r in rows
                        if r.get("problem_id") is not None
                    ]
            elif _is_missing_supabase_table(resp.status_code, resp.text, "user_submissions"):
                _SUPABASE_SUBMISSIONS_DISABLED = True
        except Exception as exc:
            logger.warning("Supabase _fetch_passed_submission_xp_rows failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        rows = conn.execute(
            """
            SELECT COALESCE(mode, 'practice'), problem_id, xp_awarded, grade, created_at
            FROM user_submissions
            WHERE user_id = ? AND status = 'passed' AND COALESCE(xp_awarded, 0) > 0
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (user_id, safe_limit),
        ).fetchall()
        return [
            {
                "mode": normalize_mode(r[0]),
                "problem_id": int(r[1] or 0),
                "status": "passed",
                "xp_awarded": int(r[2] or 0),
                "grade": str(r[3] or "Surgical"),
                "created_at": _normalize_iso_utc(r[4]),
            }
            for r in rows
            if r[1] is not None
        ]
    except Exception as exc:
        logger.debug("SQLite _fetch_passed_submission_xp_rows skipped: %s", exc)
        return []
    finally:
        if conn:
            conn.close()


def _aggregate_passed_submission_xp_by_users(user_ids: List[str]) -> Dict[str, int]:
    """Batches deduplicated passed submission XP per (user_id, mode, problem_id) for drifted zero-score rows."""
    global _SUPABASE_SUBMISSIONS_DISABLED
    out: Dict[str, int] = {}
    safe_ids = [uid for uid in user_ids if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(uid or ""))]
    if not safe_ids:
        return out

    per_user_pairs: Dict[str, Dict[Tuple[str, int], int]] = {}
    if (
        not _SUPABASE_SUBMISSIONS_DISABLED
        and SUPABASE_URL
        and SUPABASE_KEY
        and has_supabase_service_key()
    ):
        try:
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_submissions",
                params={
                    "user_id": f"in.({','.join(safe_ids)})",
                    "status": "eq.passed",
                    "xp_awarded": "gt.0",
                    "select": "user_id,mode,problem_id,xp_awarded",
                    "limit": "10000",
                },
                headers=_supabase_headers(use_service_role=True),
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list):
                    for r in rows:
                        uid = str(r.get("user_id") or "")
                        pid = r.get("problem_id")
                        if not uid or pid is None:
                            continue
                        pair = (normalize_mode(r.get("mode")), int(pid))
                        xp = max(0, int(r.get("xp_awarded") or 0))
                        pmap = per_user_pairs.setdefault(uid, {})
                        if xp > pmap.get(pair, 0):
                            pmap[pair] = xp
                    return {uid: sum(pmap.values()) for uid, pmap in per_user_pairs.items()}
            elif _is_missing_supabase_table(resp.status_code, resp.text, "user_submissions"):
                _SUPABASE_SUBMISSIONS_DISABLED = True
        except Exception as exc:
            logger.warning("Supabase _aggregate_passed_submission_xp_by_users failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        placeholders = ",".join("?" for _ in safe_ids)
        rows = conn.execute(
            f"""
            SELECT user_id, COALESCE(mode, 'practice'), problem_id, MAX(COALESCE(xp_awarded, 0))
            FROM user_submissions
            WHERE user_id IN ({placeholders}) AND status = 'passed' AND COALESCE(xp_awarded, 0) > 0
            GROUP BY user_id, COALESCE(mode, 'practice'), problem_id
            """,
            safe_ids,
        ).fetchall()
        for uid, m, pid, max_xp in rows:
            if uid and pid is not None:
                pmap = per_user_pairs.setdefault(str(uid), {})
                pair = (normalize_mode(m), int(pid))
                xp = max(0, int(max_xp or 0))
                if xp > pmap.get(pair, 0):
                    pmap[pair] = xp
        return {uid: sum(pmap.values()) for uid, pmap in per_user_pairs.items()}
    except Exception as exc:
        logger.debug("SQLite _aggregate_passed_submission_xp_by_users skipped: %s", exc)
        return out
    finally:
        if conn:
            conn.close()


def _compute_deduplicated_user_xp(
    solve_rows: Optional[List[Dict[str, Any]]],
    submission_rows: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[int, int]:
    """
    Computes authoritative (total_xp, unique_solved_count) across unique (mode, problem_id) pairs.
    Duplicate solves/submissions for the same (mode, problem_id) never inflate total XP.
    """
    xp_by_pair: Dict[Tuple[str, int], int] = {}
    solve_pairs: Set[Tuple[str, int]] = set()

    for r in solve_rows or ():
        pid = int(r.get("problem_id") or 0)
        if pid <= 0 or is_unranked_ai_entry(r.get("mode"), pid):
            continue
        pair = (normalize_mode(r.get("mode")), pid)
        solve_pairs.add(pair)
        pts = max(0, int(r.get("best_points") or 0))
        if pts >= xp_by_pair.get(pair, 0):
            xp_by_pair[pair] = pts

    for s in submission_rows or ():
        if str(s.get("status") or "").lower() != "passed":
            continue
        pid = int(s.get("problem_id") or 0)
        if pid <= 0 or is_unranked_ai_entry(s.get("mode"), pid):
            continue
        pair = (normalize_mode(s.get("mode")), pid)
        xp = max(0, int(s.get("xp_awarded") or 0))
        if xp > 0:
            solve_pairs.add(pair)
            if xp > xp_by_pair.get(pair, 0):
                xp_by_pair[pair] = xp

    return sum(xp_by_pair.values()), len(solve_pairs)


def reconcile_user_xp_and_solves(
    user_id: str,
    profile: Optional[Dict[str, Any]],
    solve_rows: Optional[List[Dict[str, Any]]] = None,
    submission_rows: Optional[List[Dict[str, Any]]] = None,
    persist_if_drifted: bool = True,
) -> Tuple[int, int]:
    """
    Returns authoritative (total_xp, total_solved) reconciling user_profiles against user_solves
    and passed user_submissions. Optionally persists backfilled values when profile has drifted.
    """
    prof = profile or {}
    stored_score = max(0, int(prof.get("score") or 0))
    stored_solves = max(0, int(prof.get("solves") or 0))

    rows = solve_rows if solve_rows is not None else []
    sub_rows = submission_rows
    has_zero_point_solve = any(int(r.get("best_points") or 0) <= 0 for r in rows)

    if sub_rows is None and (stored_score == 0 or has_zero_point_solve):
        sub_rows = _fetch_passed_submission_xp_rows(user_id, limit=2000)
    elif sub_rows is not None and len(sub_rows) >= 50 and (stored_score == 0 or has_zero_point_solve):
        # Recent submissions slice is capped; fetch full passed XP projection to prevent missing older solves
        full_passed = _fetch_passed_submission_xp_rows(user_id, limit=2000)
        if full_passed:
            sub_rows = full_passed

    agg_xp, agg_solves = _compute_deduplicated_user_xp(rows, sub_rows)
    final_score = max(stored_score, agg_xp)
    final_solves = max(stored_solves, agg_solves)

    stored_streak = max(0, int(prof.get("streak") or 0))
    stored_max_streak = max(0, int(prof.get("max_streak") or 0))
    stored_last_date = prof.get("last_streak_date")
    eff_streak, unified_max_streak, resolved_last_date = compute_unified_streak(prof, rows)
    streak_drifted = (
        bool(rows)
        and (
            eff_streak > stored_streak
            or unified_max_streak > stored_max_streak
            or (stored_last_date is None and resolved_last_date is not None)
        )
    )

    if (
        persist_if_drifted
        and is_valid_user_id(user_id)
        and not _is_dummy_test_account(user_id, prof.get("username"))
        and (final_score > stored_score or final_solves > stored_solves or streak_drifted)
    ):
        healed = {
            "id": user_id,
            "username": prof.get("username") or "Engineer",
            "streak": max(stored_streak, eff_streak),
            "max_streak": max(stored_max_streak, unified_max_streak),
            "last_streak_date": resolved_last_date or stored_last_date,
            "score": final_score,
            "solves": final_solves,
            "tier": compute_rank_tier(final_score, prof.get("tier")),
        }
        _upsert_sqlite_profile(healed)
        _upsert_supabase_profile(healed)
        invalidate_leaderboard_cache()

    return final_score, final_solves


def _aggregate_solve_metrics_by_user(user_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    Single batched read of user_solves returning per-user mode counts, deduplicated XP sum,
    deduplicated total solve count, and solved_at timestamps for streak parity.
    """
    out: Dict[str, Dict[str, Any]] = {
        str(uid): {
            "modes": {m: 0 for m in VALID_MODES},
            "xp": 0,
            "total_solved": 0,
            "solve_rows": [],
        }
        for uid in user_ids
        if uid
    }
    if not out:
        return out

    safe_ids = [uid for uid in out.keys() if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", uid)]
    if SUPABASE_URL and SUPABASE_KEY and safe_ids:
        try:
            use_srv = has_supabase_service_key()
            id_filter = f"in.({','.join(safe_ids)})"
            for select_cols in (
                "user_id,mode,problem_id,best_points,solved_at",
                "user_id,mode,problem_id,best_points",
                "user_id,problem_id,best_points",
                "user_id,mode",
                "user_id",
            ):
                resp = _SUPABASE_HTTP.get(
                    "/rest/v1/user_solves",
                    params={
                        "user_id": id_filter,
                        "select": select_cols,
                        "limit": "10000",
                    },
                    headers=_supabase_headers(use_service_role=use_srv),
                )
                if resp.status_code != 400:
                    break
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list):
                    per_user_pairs: Dict[str, Dict[Tuple[str, int], int]] = {}
                    for r in rows:
                        uid = str(r.get("user_id") or "")
                        if uid not in out:
                            continue
                        raw_m = r.get("mode")
                        pid_raw = r.get("problem_id")
                        if r.get("solved_at"):
                            out[uid]["solve_rows"].append({"solved_at": _normalize_iso_utc(r.get("solved_at"))})
                        if is_unranked_ai_entry(raw_m, pid_raw):
                            continue
                        norm_m = normalize_mode(raw_m)
                        if pid_raw is None:
                            out[uid]["modes"][norm_m] = out[uid]["modes"].get(norm_m, 0) + 1
                            out[uid]["total_solved"] += 1
                            pts = max(0, int(r.get("best_points") or 0))
                            out[uid]["xp"] += pts
                        else:
                            pair = (norm_m, int(pid_raw))
                            pmap = per_user_pairs.setdefault(uid, {})
                            pts = max(0, int(r.get("best_points") or 0))
                            if pair not in pmap:
                                pmap[pair] = pts
                                out[uid]["modes"][norm_m] = out[uid]["modes"].get(norm_m, 0) + 1
                            elif pts > pmap[pair]:
                                pmap[pair] = pts
                    for uid, pmap in per_user_pairs.items():
                        out[uid]["total_solved"] = len(pmap)
                        out[uid]["xp"] = sum(pmap.values())
                    return out
            else:
                logger.warning(
                    "Supabase _aggregate_solve_metrics_by_user returned HTTP %s, falling back to SQLite",
                    resp.status_code,
                )
        except Exception as exc:
            logger.warning("Supabase _aggregate_solve_metrics_by_user failed (%s), falling back to SQLite: %s", type(exc).__name__, exc)

    conn = None
    try:
        conn = get_runtime_connection()
        placeholders = ",".join("?" for _ in safe_ids)
        if placeholders:
            rows = conn.execute(
                f"""
                SELECT user_id, COALESCE(mode, 'practice'), problem_id, MAX(COALESCE(best_points, 0)), MAX(solved_at)
                FROM user_solves
                WHERE user_id IN ({placeholders})
                GROUP BY user_id, COALESCE(mode, 'practice'), problem_id
                """,
                safe_ids,
            ).fetchall()
            for uid, row_mode, pid, pts, ts in rows:
                if uid in out:
                    if ts:
                        out[uid]["solve_rows"].append({"solved_at": _normalize_iso_utc(ts)})
                    if is_unranked_ai_entry(row_mode, pid):
                        continue
                    norm_m = normalize_mode(row_mode)
                    out[uid]["modes"][norm_m] = out[uid]["modes"].get(norm_m, 0) + 1
                    out[uid]["total_solved"] += 1
                    out[uid]["xp"] += max(0, int(pts or 0))
    except Exception as exc:
        logger.debug("Mode solve aggregation skipped: %s", exc)
    finally:
        if conn:
            conn.close()
    return out


def _aggregate_mode_solves_by_user(user_ids: List[str]) -> Dict[str, Dict[str, int]]:
    metrics = _aggregate_solve_metrics_by_user(user_ids)
    return {uid: dict(data["modes"]) for uid, data in metrics.items()}


def fetch_leaderboard_page_with_cache_status(
    limit: int = 50,
    offset: int = 0,
    mode: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Returns (leaderboard_payload, 'HIT'|'MISS') with a 45s TTL cache and single-flight miss guard."""
    safe_limit = min(100, max(1, int(limit)))
    safe_offset = max(0, int(offset))
    mode_key = normalize_mode(mode) if (mode and str(mode).strip().lower() not in ("all", "")) else "all"
    scope_key = (*_leaderboard_cache_scope_key(), mode_key, safe_limit, safe_offset)
    now = time.monotonic()

    with _LEADERBOARD_CACHE_LOCK:
        cached_page = _LEADERBOARD_PAGE_CACHE.get(scope_key)
        if cached_page and (now - cached_page[0]) < _LEADERBOARD_CACHE_TTL_SEC:
            payload = cached_page[1]
            return (
                {
                    **payload,
                    "leaderboard": [dict(entry) for entry in payload["leaderboard"]],
                },
                "HIT",
            )

    with _LEADERBOARD_FETCH_LOCK:
        now = time.monotonic()
        with _LEADERBOARD_CACHE_LOCK:
            cached_page = _LEADERBOARD_PAGE_CACHE.get(scope_key)
            if cached_page and (now - cached_page[0]) < _LEADERBOARD_CACHE_TTL_SEC:
                payload = cached_page[1]
                return (
                    {
                        **payload,
                        "leaderboard": [dict(entry) for entry in payload["leaderboard"]],
                    },
                    "HIT",
                )

        clean_rows, _ = _load_ranked_users_list()
        total_count = len(clean_rows)
        page_slice = clean_rows[safe_offset : safe_offset + safe_limit]

        entries: List[Dict[str, Any]] = []
        for idx, row in enumerate(page_slice, start=safe_offset + 1):
            uid = row["id"]
            mc = row.get("mode_counts") or {m: 0 for m in VALID_MODES}
            total_solved = max(
                row["solves"],
                mc["practice"] + mc["interview"] + mc["real_world"],
            )
            entries.append({
                "rank": idx,
                "id": uid,
                "user_id": uid,
                "full_name": row.get("full_name") or row.get("username") or "Engineer",
                "display_name": row.get("full_name") or row.get("username") or "Engineer",
                "username": row.get("username"),
                "score": row["score"],
                "total_xp": row["score"],
                "solves": total_solved,
                "total_solved": total_solved,
                "practice_solved": mc["practice"],
                "interview_solved": mc["interview"],
                "real_world_solved": mc["real_world"],
                "streak": row["streak"],
                "current_streak": row["streak"],
                "max_streak": row.get("max_streak", row["streak"]),
                "tier": row["tier"],
            })

        result_payload = {
            "total": total_count,
            "limit": safe_limit,
            "offset": safe_offset,
            "leaderboard": entries,
        }
        with _LEADERBOARD_CACHE_LOCK:
            _LEADERBOARD_PAGE_CACHE[scope_key] = (
                time.monotonic(),
                {**result_payload, "leaderboard": [dict(e) for e in entries]},
            )
        return result_payload, "MISS"


def fetch_leaderboard_page(
    limit: int = 50,
    offset: int = 0,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Returns real ranked users from Supabase / runtime SQLite with a 45s TTL cache."""
    payload, _ = fetch_leaderboard_page_with_cache_status(limit=limit, offset=offset, mode=mode)
    return payload


def _build_difficulty_breakdown_and_totals(
    solve_rows: List[Dict[str, Any]],
) -> Tuple[Dict[str, int], Dict[str, Dict[str, int]]]:
    mode_counts = {m: 0 for m in VALID_MODES}
    diff_solved = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    diff_totals = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}

    diff_maps: Dict[str, Dict[int, str]] = {m: {} for m in VALID_MODES}

    for mode_name, count_for_totals in (
        ("practice", True),
        ("interview", False),
        ("real_world", False),
    ):
        try:
            snap = get_cached_catalog_snapshot(mode_name)
            diff_maps[mode_name] = snap["diff_by_id"]
            if count_for_totals:
                diff_totals = dict(snap["title_diff_totals"])
        except Exception as exc:
            logger.debug("Catalog diff summary skipped for %s: %s", mode_name, exc)

    seen_pairs: Set[Tuple[str, int]] = set()
    for row in solve_rows:
        pid = int(row.get("problem_id") or 0)
        if pid <= 0 or is_unranked_ai_entry(row.get("mode"), pid):
            continue
        m = normalize_mode(row.get("mode"))
        if (m, pid) in seen_pairs:
            continue
        seen_pairs.add((m, pid))
        mode_counts[m] += 1
        diff_label = diff_maps.get(m, {}).get(pid, "Medium")
        if diff_label in diff_solved:
            diff_solved[diff_label] += 1

    breakdown = {
        tier: {"solved": diff_solved[tier], "total": diff_totals[tier]}
        for tier in ("Very Easy", "Easy", "Medium", "Hard")
    }
    return mode_counts, breakdown


def _merge_solve_rows_with_passed_submissions(
    solve_rows: List[Dict[str, Any]],
    submission_rows: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Backfills missing entries from passed user_submissions keyed by (mode, problem_id), preserving mode='ai'."""
    merged_by_key: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for row in solve_rows or []:
        if row.get("problem_id") is None:
            continue
        pid = int(row["problem_id"])
        is_ai = is_unranked_ai_entry(row.get("mode"), pid)
        m = "ai" if is_ai else normalize_mode(row.get("mode"))
        key = (m, pid)
        merged_by_key[key] = {**dict(row), "mode": m}

    for sub in submission_rows or []:
        if str(sub.get("status") or "").lower() != "passed" or sub.get("problem_id") is None:
            continue
        pid = int(sub["problem_id"])
        is_ai = is_unranked_ai_entry(sub.get("mode"), pid)
        m = "ai" if is_ai else normalize_mode(sub.get("mode"))
        key = (m, pid)
        pts = 0 if is_ai else int(sub.get("xp_awarded") or 0)
        ts = _normalize_iso_utc(sub.get("created_at") or sub.get("solved_at"))
        grade = str(sub.get("grade") or sub.get("patch_grade") or "Surgical")
        existing = merged_by_key.get(key)
        if existing is None:
            merged_by_key[key] = {
                "problem_id": pid,
                "mode": m,
                "best_points": pts,
                "best_grade": grade,
                "solved_at": ts,
            }
        else:
            if pts > int(existing.get("best_points") or 0):
                existing["best_points"] = pts
            if not existing.get("solved_at") and ts:
                existing["solved_at"] = ts

    result = list(merged_by_key.values())
    result.sort(key=lambda r: str(r.get("solved_at") or ""), reverse=True)
    return result


def fetch_profile_me_bundle(
    user_id: str,
    username: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Builds the authoritative authenticated /api/profile/me payload."""
    profile = fetch_user_profile(user_id=user_id, access_token=access_token)
    if not profile:
        profile = ensure_user_profile(user_id=user_id, username=username)

    raw_solve_rows = fetch_user_solve_history(user_id=user_id, access_token=access_token, limit=2000)
    submissions = fetch_user_submissions(user_id=user_id, limit=50)
    all_passed_subs: Optional[List[Dict[str, Any]]] = None
    if not raw_solve_rows or len(raw_solve_rows) < int(profile.get("solves") or 0):
        all_passed_subs = _fetch_passed_submission_xp_rows(user_id, limit=2000)
    solve_rows = _merge_solve_rows_with_passed_submissions(
        raw_solve_rows,
        all_passed_subs if all_passed_subs else submissions,
    )
    activity = compute_activity_summary(solve_rows)
    effective_streak, max_streak, _ = compute_unified_streak(profile, solve_rows)
    score_val, reconciled_solves = reconcile_user_xp_and_solves(
        user_id=user_id,
        profile=profile,
        solve_rows=solve_rows,
        submission_rows=submissions,
        persist_if_drifted=True,
    )
    mode_counts, diff_breakdown = _build_difficulty_breakdown_and_totals(solve_rows)
    total_solved = max(
        reconciled_solves,
        mode_counts["practice"] + mode_counts["interview"] + mode_counts["real_world"],
    )

    total_subs = len(submissions)
    passed_subs = sum(1 for s in submissions if s.get("status") == "passed")
    pass_rate = round((passed_subs / total_subs) * 100.0, 1) if total_subs > 0 else (100.0 if total_solved > 0 else 0.0)

    rank_pos: Optional[int] = None
    if score_val > 0 or total_solved > 0:
        rank_pos, total_ranked = _compute_user_global_rank(user_id, score_val)
    else:
        _, total_ranked = _compute_user_global_rank(user_id, 0)

    display_name, handle = _resolve_profile_identity(profile, fallback_name=username)
    tier_label = compute_rank_tier(score_val, profile.get("tier"))

    return {
        "identity": {
            "id": user_id,
            "username": handle,
            "full_name": display_name,
            "display_name": display_name,
            "initials": _make_initials(display_name),
            "tier": tier_label,
            "rank": rank_pos,
            "total_ranked": total_ranked,
        },
        "id": user_id,
        "username": handle,
        "display_name": display_name,
        "full_name": display_name,
        "github_username": str(profile.get("github_username") or ""),
        "location": str(profile.get("location") or ""),
        "bio": str(profile.get("bio") or ""),
        "portfolio_url": str(profile.get("portfolio_url") or ""),
        "preferred_language": str(profile.get("preferred_language") or "python"),
        "tier": tier_label,
        "rank": rank_pos,
        "score": score_val,
        "total_xp": score_val,
        "solves": total_solved,
        "total_solved": total_solved,
        "practice_solved": mode_counts["practice"],
        "interview_solved": mode_counts["interview"],
        "real_world_solved": mode_counts["real_world"],
        "streak": effective_streak,
        "current_streak": effective_streak,
        "max_streak": max_streak,
        "pass_rate": pass_rate,
        "total_submissions": total_subs,
        "passed_submissions": passed_subs,
        "total_active_days": int(activity.get("total_active_days") or 0),
        "solve_dates": activity.get("solve_dates") or [],
        "daily_activity": activity.get("daily_activity") or [],
        "difficulty_breakdown": diff_breakdown,
        "recent_submissions": submissions[:20],
        "recent_solves": _enrich_recent_solves_metadata(solve_rows[:20]),
    }


def _parse_utc_dt(raw_ts: Any) -> Optional[datetime]:
    if not raw_ts:
        return None
    s = str(raw_ts).strip()
    if not s:
        return None
    try:
        cleaned = s.replace(" ", "T")
        if cleaned.endswith("Z"):
            return datetime.fromisoformat(cleaned[:-1] + "+00:00").astimezone(timezone.utc)
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def get_interview_time_limit_seconds(problem_id: int, mode: str = "interview") -> int:
    meta = _fetch_catalog_problem_meta(int(problem_id), normalize_mode(mode))
    return INTERVIEW_TIME_LIMITS.get(meta["difficulty"], INTERVIEW_DEFAULT_TIME_LIMIT_SEC)


def _fetch_supabase_active_session(
    user_id: str, mode: str, problem_id: int, session_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    global _SUPABASE_SESSIONS_DISABLED
    if (
        _SUPABASE_SESSIONS_DISABLED
        or not (SUPABASE_URL and SUPABASE_KEY and has_supabase_service_key())
    ):
        return None
    params: Dict[str, str] = {
        "user_id": f"eq.{user_id}",
        "mode": f"eq.{mode}",
        "problem_id": f"eq.{int(problem_id)}",
        "select": "id,user_id,mode,problem_id,started_at,expires_at,submitted_at,elapsed_seconds,status",
        "order": "started_at.desc",
        "limit": "1",
    }
    if session_id:
        params["id"] = f"eq.{session_id}"
    else:
        params["status"] = "eq.active"
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/interview_sessions",
            params=params,
            headers=_supabase_headers(use_service_role=True),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                return rows[0]
            return None
        if _is_missing_supabase_table(resp.status_code, resp.text, "interview_sessions"):
            _SUPABASE_SESSIONS_DISABLED = True
            logger.warning("Supabase interview_sessions table unavailable (HTTP %s); falling back to SQLite.", resp.status_code)
        else:
            logger.warning("Supabase _fetch_supabase_active_session returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase _fetch_supabase_active_session failed (%s): %s", type(exc).__name__, exc)
    return None


def _upsert_supabase_session(session_row: Dict[str, Any]) -> None:
    global _SUPABASE_SESSIONS_DISABLED
    if (
        _SUPABASE_SESSIONS_DISABLED
        or not (SUPABASE_URL and SUPABASE_KEY and has_supabase_service_key())
    ):
        return
    try:
        resp = _SUPABASE_HTTP.post(
            "/rest/v1/interview_sessions",
            params={"on_conflict": "id"},
            headers=_supabase_headers(prefer="resolution=merge-duplicates,return=minimal", use_service_role=True),
            json=session_row,
        )
        if resp.status_code not in (200, 201, 204):
            if _is_missing_supabase_table(resp.status_code, resp.text, "interview_sessions"):
                _SUPABASE_SESSIONS_DISABLED = True
                logger.warning("Supabase interview_sessions table unavailable (HTTP %s); disabling cloud session writes.", resp.status_code)
            else:
                logger.warning("Supabase _upsert_supabase_session returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase _upsert_supabase_session failed (%s): %s", type(exc).__name__, exc)


def get_valid_active_interview_session(
    user_id: Optional[str],
    mode: str,
    problem_id: int,
) -> Optional[Dict[str, Any]]:
    """
    Returns an unexpired active timed session for (user_id, mode, problem_id) if one exists.
    Finalizes any stale expired active session and returns None without creating a new session.
    """
    if not user_id or not is_valid_user_id(user_id):
        return None
    norm_mode = normalize_mode(mode)
    pid = int(problem_id)
    now_utc = datetime.now(timezone.utc)

    existing: Optional[Dict[str, Any]] = None
    conn = get_runtime_connection()
    try:
        row = conn.execute(
            """
            SELECT id, user_id, mode, problem_id, started_at, expires_at, submitted_at, elapsed_seconds, status
            FROM interview_sessions
            WHERE user_id = ? AND mode = ? AND problem_id = ? AND status = 'active'
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (user_id, norm_mode, pid),
        ).fetchone()
        if row:
            existing = {
                "id": row[0],
                "user_id": row[1],
                "mode": row[2],
                "problem_id": int(row[3]),
                "started_at": row[4],
                "expires_at": row[5],
                "submitted_at": row[6],
                "elapsed_seconds": row[7],
                "status": row[8],
            }
    finally:
        conn.close()

    if existing is None:
        existing = _fetch_supabase_active_session(user_id, norm_mode, pid)

    if existing and existing.get("status") == "active":
        exp_dt = _parse_utc_dt(existing.get("expires_at"))
        start_dt = _parse_utc_dt(existing.get("started_at"))
        if exp_dt and start_dt and now_utc <= exp_dt + timedelta(seconds=INTERVIEW_GRACE_SECONDS):
            rem = max(0, int((exp_dt - now_utc).total_seconds()))
            total_limit = max(1, int(round((exp_dt - start_dt).total_seconds())))
            return {
                "session_id": existing["id"],
                "mode": norm_mode,
                "problem_id": pid,
                "started_at": start_dt.isoformat().replace("+00:00", "Z"),
                "expires_at": exp_dt.isoformat().replace("+00:00", "Z"),
                "time_limit_seconds": total_limit,
                "remaining_seconds": rem,
                "status": "active",
            }
        if exp_dt and start_dt:
            expired_elapsed = max(0, int((now_utc - start_dt).total_seconds()))
            finalize_interview_session(existing["id"], "expired", expired_elapsed, submitted_at=now_utc)
    return None


def start_or_get_interview_session(
    user_id: str,
    mode: str,
    problem_id: int,
    time_limit_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Returns an existing unexpired active timed session for (user_id, mode, problem_id)
    or creates a new server-clock session if none is active.
    """
    norm_mode = normalize_mode(mode)
    pid = int(problem_id)
    active = get_valid_active_interview_session(user_id=user_id, mode=norm_mode, problem_id=pid)
    if active:
        return active

    limit_sec = int(time_limit_seconds or get_interview_time_limit_seconds(pid, norm_mode))
    now_utc = datetime.now(timezone.utc)

    session_id = str(uuid.uuid4())
    started_at_iso = now_utc.isoformat().replace("+00:00", "Z")
    expires_at_dt = now_utc + timedelta(seconds=limit_sec)
    expires_at_iso = expires_at_dt.isoformat().replace("+00:00", "Z")
    record = {
        "id": session_id,
        "user_id": user_id,
        "mode": norm_mode,
        "problem_id": pid,
        "started_at": started_at_iso,
        "expires_at": expires_at_iso,
        "submitted_at": None,
        "elapsed_seconds": None,
        "status": "active",
    }

    conn = get_runtime_connection()
    try:
        conn.execute(
            """
            INSERT INTO interview_sessions (
                id, user_id, mode, problem_id, started_at, expires_at, submitted_at, elapsed_seconds, status
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, 'active')
            """,
            (session_id, user_id, norm_mode, pid, started_at_iso, expires_at_iso),
        )
        conn.commit()
    finally:
        conn.close()

    _upsert_supabase_session(record)
    return {
        "session_id": session_id,
        "mode": norm_mode,
        "problem_id": pid,
        "started_at": started_at_iso,
        "expires_at": expires_at_iso,
        "time_limit_seconds": limit_sec,
        "remaining_seconds": limit_sec,
        "status": "active",
    }


def get_interview_session_for_submit(
    user_id: str,
    mode: str,
    problem_id: int,
    session_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    norm_mode = normalize_mode(mode)
    pid = int(problem_id)
    conn = get_runtime_connection()
    try:
        if session_id:
            row = conn.execute(
                """
                SELECT id, user_id, mode, problem_id, started_at, expires_at, submitted_at, elapsed_seconds, status
                FROM interview_sessions
                WHERE id = ? AND user_id = ? AND mode = ? AND problem_id = ?
                LIMIT 1
                """,
                (session_id, user_id, norm_mode, pid),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT id, user_id, mode, problem_id, started_at, expires_at, submitted_at, elapsed_seconds, status
                FROM interview_sessions
                WHERE user_id = ? AND mode = ? AND problem_id = ? AND status = 'active'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (user_id, norm_mode, pid),
            ).fetchone()
        if row:
            return {
                "id": row[0],
                "user_id": row[1],
                "mode": row[2],
                "problem_id": int(row[3]),
                "started_at": row[4],
                "expires_at": row[5],
                "submitted_at": row[6],
                "elapsed_seconds": row[7],
                "status": row[8],
            }
    finally:
        conn.close()

    return _fetch_supabase_active_session(user_id, norm_mode, pid, session_id=session_id)


def finalize_interview_session(
    session_id: str,
    status: str,
    elapsed_seconds: int,
    submitted_at: Optional[datetime] = None,
) -> None:
    if not session_id:
        return
    sub_dt = submitted_at or datetime.now(timezone.utc)
    sub_iso = sub_dt.isoformat().replace("+00:00", "Z")
    safe_elapsed = max(0, int(elapsed_seconds or 0))
    clean_status = status if status in ("completed", "expired") else "expired"

    existing_row = None
    conn = get_runtime_connection()
    try:
        conn.execute(
            """
            UPDATE interview_sessions
            SET status = ?, submitted_at = ?, elapsed_seconds = ?
            WHERE id = ?
            """,
            (clean_status, sub_iso, safe_elapsed, session_id),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT id, user_id, mode, problem_id, started_at, expires_at, submitted_at, elapsed_seconds, status
            FROM interview_sessions WHERE id = ?
            """,
            (session_id,),
        ).fetchone()
        if row:
            existing_row = {
                "id": row[0],
                "user_id": row[1],
                "mode": row[2],
                "problem_id": int(row[3]),
                "started_at": row[4],
                "expires_at": row[5],
                "submitted_at": row[6],
                "elapsed_seconds": row[7],
                "status": row[8],
            }
    finally:
        conn.close()

    if existing_row:
        _upsert_supabase_session(existing_row)



def get_language_variants_connection() -> sqlite3.Connection:
    """Opens language_variants.db with busy_timeout=5000, WAL mode, and 16 MB read cache."""
    db_path = Path(LANGUAGE_VARIANTS_DB_PATH)
    resolved_key = str(db_path.resolve())
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-16000;")
        if resolved_key not in _LANG_VARIANTS_WAL_INITIALIZED_PATHS:
            with _LANG_VARIANTS_INIT_LOCK:
                if resolved_key not in _LANG_VARIANTS_WAL_INITIALIZED_PATHS:
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                    _LANG_VARIANTS_WAL_INITIALIZED_PATHS.add(resolved_key)
    except Exception:
        conn.close()
        raise
    return conn


def ensure_language_variants_db() -> None:
    """Initializes the local SQLite translation cache table in WAL mode if missing."""
    with _LANG_VARIANTS_INIT_LOCK:
        target_path = Path(LANGUAGE_VARIANTS_DB_PATH)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        # On first boot with a separate writable DATA_DIR, seed from the bundled catalog cache.
        if (
            _RAW_DATA_DIR
            and not target_path.exists()
            and target_path == (DATA_DIR / "language_variants.db")
            and _SEED_LANGUAGE_VARIANTS_DB_PATH.exists()
            and target_path.resolve() != _SEED_LANGUAGE_VARIANTS_DB_PATH.resolve()
        ):
            shutil.copy2(_SEED_LANGUAGE_VARIANTS_DB_PATH, target_path)
            logger.info("Seeded %s from %s", target_path, _SEED_LANGUAGE_VARIANTS_DB_PATH)
        conn = sqlite3.connect(target_path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-16000;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS problem_translations (
                    mode TEXT NOT NULL,
                    problem_id INTEGER NOT NULL,
                    language TEXT NOT NULL,
                    buggy_code TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY (mode, problem_id, language)
                )
                """
            )
            conn.commit()
            _LANG_VARIANTS_WAL_INITIALIZED_PATHS.add(str(target_path.resolve()))
        finally:
            conn.close()


def fetch_sqlite_cached_translation_keys() -> Set[Tuple[str, int, str]]:
    """Loads all permanently cached (mode, problem_id, language) keys from language_variants.db."""
    ensure_language_variants_db()
    conn = get_language_variants_connection()
    try:
        rows = conn.execute(
            """
            SELECT mode, problem_id, language
            FROM problem_translations
            WHERE TRIM(COALESCE(buggy_code, '')) != ''
            """
        ).fetchall()
        return {
            (normalize_mode(row[0]), int(row[1]), str(row[2] or "").strip().lower())
            for row in rows
            if row[1] is not None and row[2]
        }
    except Exception as exc:
        logger.warning("SQLite translation key listing failed: %s", exc)
        return set()
    finally:
        conn.close()


def fetch_sqlite_problem_translation(mode: str, problem_id: int, language: str) -> Optional[str]:
    """Reads a permanently cached translated starter snippet from local SQLite."""
    ensure_language_variants_db()
    norm_mode = normalize_mode(mode)
    norm_lang = str(language or "").strip().lower()
    if not norm_lang:
        return None
    conn = get_language_variants_connection()
    try:
        row = conn.execute(
            """
            SELECT buggy_code
            FROM problem_translations
            WHERE mode = ? AND problem_id = ? AND language = ?
            """,
            (norm_mode, int(problem_id), norm_lang),
        ).fetchone()
        if row and isinstance(row[0], str) and row[0].strip():
            return row[0]
        return None
    except Exception as exc:
        logger.warning("SQLite translation cache read failed: %s", exc)
        return None
    finally:
        conn.close()


def save_sqlite_problem_translation(mode: str, problem_id: int, language: str, buggy_code: str) -> bool:
    """Persists a translated starter snippet into local SQLite permanent cache."""
    if not isinstance(buggy_code, str) or not buggy_code.strip():
        return False
    ensure_language_variants_db()
    norm_mode = normalize_mode(mode)
    norm_lang = str(language or "").strip().lower()
    if not norm_lang:
        return False
    conn = get_language_variants_connection()
    try:
        conn.execute(
            """
            INSERT INTO problem_translations (mode, problem_id, language, buggy_code)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(mode, problem_id, language)
            DO UPDATE SET buggy_code = excluded.buggy_code
            """,
            (norm_mode, int(problem_id), norm_lang, buggy_code),
        )
        conn.commit()
        return True
    except Exception as exc:
        logger.warning("SQLite translation cache write failed: %s", exc)
        return False
    finally:
        conn.close()


def _should_disable_supabase_translations(status_code: int, body_text: str) -> bool:
    if status_code == 404:
        return True
    lowered = (body_text or "").lower()
    return "pgrst205" in lowered or (
        "problem_translations" in lowered
        and ("does not exist" in lowered or "could not find the table" in lowered)
    )


def fetch_supabase_problem_translation(mode: str, problem_id: int, language: str) -> Optional[str]:
    """Reads a cached translation from Supabase Postgres if configured and table exists."""
    global _SUPABASE_TRANSLATIONS_DISABLED
    if _SUPABASE_TRANSLATIONS_DISABLED or not (SUPABASE_URL and SUPABASE_KEY):
        return None
    norm_mode = normalize_mode(mode)
    norm_lang = str(language or "").strip().lower()
    if not norm_lang:
        return None
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/problem_translations",
            params={
                "select": "buggy_code",
                "mode": f"eq.{norm_mode}",
                "problem_id": f"eq.{int(problem_id)}",
                "language": f"eq.{norm_lang}",
                "limit": "1",
            },
            headers=_supabase_headers(use_service_role=has_supabase_service_key()),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                code = rows[0].get("buggy_code")
                if isinstance(code, str) and code.strip():
                    return code
            return None
        if _should_disable_supabase_translations(resp.status_code, resp.text):
            _SUPABASE_TRANSLATIONS_DISABLED = True
            logger.warning("Supabase problem_translations table unavailable (HTTP %s); using local SQLite translation cache.", resp.status_code)
        else:
            logger.warning("Supabase fetch_supabase_problem_translation returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase fetch_supabase_problem_translation failed (%s): %s", type(exc).__name__, exc)
    return None


def save_supabase_problem_translation(mode: str, problem_id: int, language: str, buggy_code: str) -> bool:
    """Stores a translated snippet in Supabase Postgres when service credentials are configured."""
    global _SUPABASE_TRANSLATIONS_DISABLED
    if (
        _SUPABASE_TRANSLATIONS_DISABLED
        or not (SUPABASE_URL and SUPABASE_KEY)
        or not has_supabase_service_key()
        or not isinstance(buggy_code, str)
        or not buggy_code.strip()
    ):
        return False
    norm_mode = normalize_mode(mode)
    norm_lang = str(language or "").strip().lower()
    if not norm_lang:
        return False
    try:
        resp = _SUPABASE_HTTP.post(
            "/rest/v1/problem_translations",
            params={"on_conflict": "mode,problem_id,language"},
            headers=_supabase_headers(
                prefer="resolution=merge-duplicates,return=minimal",
                use_service_role=True,
            ),
            json={
                "mode": norm_mode,
                "problem_id": int(problem_id),
                "language": norm_lang,
                "buggy_code": buggy_code,
            },
        )
        if resp.status_code in (200, 201, 204):
            return True
        if _should_disable_supabase_translations(resp.status_code, resp.text):
            _SUPABASE_TRANSLATIONS_DISABLED = True
            logger.warning("Supabase problem_translations table unavailable (HTTP %s); skipping cloud write.", resp.status_code)
        else:
            logger.warning("Supabase save_supabase_problem_translation returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase save_supabase_problem_translation failed (%s): %s", type(exc).__name__, exc)
    return False
