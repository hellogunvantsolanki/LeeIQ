import os
import re
import json
import time
import uuid
import base64
import atexit
import random
import hashlib
import logging
import sqlite3
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Tuple, Set

import httpx
from problems_data import CURATED_PROBLEMS

logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parent
DB_PATH = _BACKEND_DIR / "problems.db"
INTERVIEW_DB_PATH = _BACKEND_DIR / "interview_problems.db"
REAL_WORLD_DB_PATH = _BACKEND_DIR / "real_world_problems.db"
VALID_MODES = ("practice", "interview", "real_world")
LANGUAGE_VARIANTS_DB_PATH = _BACKEND_DIR / "language_variants.db"
RUNTIME_DB_PATH = _BACKEND_DIR / "runtime_state.db"
AI_PROBLEM_ID_THRESHOLD = 100000
_LANG_VARIANTS_INIT_LOCK = threading.Lock()
_LANG_VARIANTS_WAL_INITIALIZED_PATHS: Set[str] = set()
_RUNTIME_INIT_LOCK = threading.Lock()
_RUNTIME_WAL_INITIALIZED_PATHS: Set[str] = set()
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

# Short-lived thread-safe cache for Supabase Auth JWT verification (stores SHA-256 hashes only)
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_TOKEN_CACHE_TTL_SEC = 60.0
_TOKEN_CACHE_MAX_SIZE = 2000


def _load_env_file() -> None:
    env_path = Path(".env")
    if not env_path.exists():
        return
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
        logger.warning("Could not parse .env file: %s", exc)


_load_env_file()

SUPABASE_URL = os.getenv("SUPABASE_URL", "https://rqkymtiatlkrndsqmoys.supabase.co").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "sb_publishable_Re4QdRQd83O7RAAAAJBx4g_jc6l23_P")
SUPABASE_SERVICE_ROLE_KEY = (
    os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    or os.getenv("SUPABASE_SECRET_KEY", "").strip()
)

# Persistent HTTP keep-alive connection pool for Supabase REST & Auth APIs
_SUPABASE_HTTP = httpx.Client(
    base_url=SUPABASE_URL,
    timeout=httpx.Timeout(connect=3.0, read=5.0, write=4.0, pool=5.0),
    limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=30.0),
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


def verify_supabase_token(access_token: Optional[str]) -> Optional[Dict[str, Any]]:
    """
    Cryptographically verifies a user's Supabase JWT via Supabase Auth (/auth/v1/user)
    with a 60-second bounded in-memory cache. Returns verified user dict or None.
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
        if cached and now < cached[0]:
            return dict(cached[1])

    try:
        resp = _SUPABASE_HTTP.get(
            "/auth/v1/user",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        if resp.status_code != 200:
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

        with _TOKEN_CACHE_LOCK:
            if len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX_SIZE:
                expired_keys = [k for k, (exp_ts, _) in _TOKEN_CACHE.items() if exp_ts <= now]
                for k in expired_keys:
                    _TOKEN_CACHE.pop(k, None)
                if len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX_SIZE:
                    _TOKEN_CACHE.clear()
            _TOKEN_CACHE[token_hash] = (cache_until, verified_user)

        return dict(verified_user)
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
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


def ensure_runtime_db() -> None:
    """Initializes runtime_state.db tables safely without modifying read-only catalog DBs."""
    db_path = Path(RUNTIME_DB_PATH)
    resolved_key = str(db_path.resolve())
    with _RUNTIME_INIT_LOCK:
        if resolved_key in _RUNTIME_WAL_INITIALIZED_PATHS:
            return
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA busy_timeout=10000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_profiles (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT 'Engineer',
                    streak INTEGER DEFAULT 0,
                    max_streak INTEGER DEFAULT 0,
                    last_streak_date TEXT,
                    score INTEGER DEFAULT 0,
                    solves INTEGER DEFAULT 0,
                    tier TEXT DEFAULT 'free',
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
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
            conn.execute("DELETE FROM user_profiles WHERE id LIKE 'mock_%' OR id LIKE 'test_%'")
            conn.commit()
            _RUNTIME_WAL_INITIALIZED_PATHS.add(resolved_key)
        finally:
            conn.close()


def get_catalog_connection(mode: Optional[str] = None) -> sqlite3.Connection:
    """Opens the selected problem catalog SQLite database strictly read-only."""
    db_path = get_problem_db_path(mode)
    if not db_path.exists():
        raise FileNotFoundError(f"Catalog database not found: {db_path}")
    return sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, timeout=10.0)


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


def insert_ai_problem_to_supabase(problem: Dict[str, Any]) -> Optional[int]:
    """Inserts a verified AI bug into Supabase ai_problems (returns permanent ID >= 100001)."""
    if not SUPABASE_SERVICE_ROLE_KEY:
        return None
    try:
        cat = validate_category_filter(problem.get("category")) or "Algorithms"
        diff = validate_difficulty_filter(problem.get("difficulty")) or "Medium"
        payload = {
            "title": problem["title"],
            "description": problem["description"],
            "difficulty": diff,
            "category": cat,
            "tags": problem.get("tags", []),
            "language": problem.get("language", "python"),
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
                return int(rows[0]["id"])
        else:
            logger.warning("Supabase ai_problems insert HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Supabase ai_problems insert failed: %s", exc)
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
            headers=_supabase_headers(),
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
            headers=_supabase_headers(prefer="count=exact"),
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
    except Exception:
        pass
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
            headers=_supabase_headers(),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                return _normalize_supabase_problem(rows[0])
    except Exception as exc:
        logger.warning("Supabase fetch AI problem #%s failed: %s", problem_id, exc)
    return None


# ---------------------------------------------------------------------------
# Problem Catalog Queries (Local Curated SQLite + Supabase AI Pool)
# ---------------------------------------------------------------------------

def fetch_categories_summary(mode: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns deduplicated track counts from the selected mode's catalog
    (matching GET /problems COUNT(DISTINCT title) so counts are 100% identical
    across problem-directory.html, index.html, and profile.html).
    """
    counts: Dict[str, int] = {}
    conn = get_catalog_connection(mode)
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT category, COUNT(DISTINCT title) as count
            FROM problems
            GROUP BY category
        """)
        for cat_name, cnt in cursor.fetchall():
            if cat_name:
                counts[cat_name] = int(cnt)
    finally:
        conn.close()

    categories = [{"name": k, "count": counts[k]} for k in sorted(counts.keys())]
    return {"total": sum(counts.values()), "categories": categories}


def fetch_random_problem(
    category: Optional[str] = None,
    difficulty: Optional[str] = None,
    exclude_id: Optional[int] = None,
    mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    safe_cat = validate_category_filter(category)
    safe_diff = validate_difficulty_filter(difficulty)

    conn = get_catalog_connection(mode)
    try:
        cursor = conn.cursor()

        def query_problem(ignore_exclude: bool = False):
            conditions = []
            params: List[Any] = []

            if safe_cat:
                conditions.append("LOWER(category) = LOWER(?)")
                params.append(safe_cat)

            if safe_diff:
                conditions.append("LOWER(difficulty) = LOWER(?)")
                params.append(safe_diff)

            if exclude_id is not None and not ignore_exclude:
                conditions.append("id != ?")
                params.append(int(exclude_id))

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            table_cols = {c[1] for c in cursor.execute("PRAGMA table_info(problems)").fetchall()}
            extra_cols = []
            extra_cols.append("sector" if "sector" in table_cols else "NULL AS sector")
            extra_cols.append("bug_category" if "bug_category" in table_cols else "NULL AS bug_category")
            extra_cols.append("followup_question" if "followup_question" in table_cols else "NULL AS followup_question")
            sql = f"""
                SELECT id, title, description, difficulty, category, tags, language, buggy_code, test_cases, hint, {', '.join(extra_cols)}
                FROM problems
                {where_clause}
                ORDER BY RANDOM()
                LIMIT 1
            """
            cursor.execute(sql, params)
            return cursor.fetchone()

        row = query_problem(ignore_exclude=False)
        if not row and exclude_id is not None:
            row = query_problem(ignore_exclude=True)
    finally:
        conn.close()

    if not row:
        return None

    tags = json.loads(row[5]) if isinstance(row[5], str) else (row[5] or [])
    test_cases = json.loads(row[8]) if isinstance(row[8], str) else (row[8] or [])

    result_obj = {
        "id": row[0],
        "title": row[1],
        "description": row[2],
        "difficulty": row[3],
        "category": row[4],
        "tags": tags,
        "language": row[6] or "python",
        "buggy_code": row[7],
        "test_cases": test_cases,
        "hint": row[9],
    }
    if row[10]:
        result_obj["sector"] = row[10]
    if row[11]:
        result_obj["bug_category"] = row[11]
    if row[12]:
        result_obj["followup_question"] = row[12]
    return result_obj


def fetch_problem_eval_data(
    problem_id: int,
    mode: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Fetches test_cases + buggy_code from Supabase (AI IDs >= 100000) or selected catalog (< 100000)."""
    pid = int(problem_id)
    if pid >= AI_PROBLEM_ID_THRESHOLD:
        prob = _fetch_supabase_ai_problem_by_id(pid)
        if prob:
            return prob.get("test_cases", []), prob.get("buggy_code")
        return [], None

    conn = get_catalog_connection(mode)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT test_cases, buggy_code FROM problems WHERE id = ?", (pid,))
        row = cursor.fetchone()
    finally:
        conn.close()
    if not row:
        return [], None
    raw_tests, starter_code = row[0], row[1]
    tests = json.loads(raw_tests) if isinstance(raw_tests, str) else (raw_tests or [])
    return tests, starter_code


def fetch_problem_hint(problem_id: int, mode: Optional[str] = None) -> Optional[str]:
    pid = int(problem_id)
    if pid >= AI_PROBLEM_ID_THRESHOLD:
        prob = _fetch_supabase_ai_problem_by_id(pid)
        return prob.get("hint") if prob else None

    conn = get_catalog_connection(mode)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT hint FROM problems WHERE id = ?", (pid,))
        row = cursor.fetchone()
    finally:
        conn.close()
    return row[0] if (row and row[0]) else None


def fetch_real_world_post_solve_details(problem_id: int) -> Optional[Dict[str, Optional[str]]]:
    """Fetches post-solve incident metadata (root_cause & followup_question) strictly after passing."""
    conn = None
    try:
        conn = get_catalog_connection("real_world")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM problems WHERE id = ?", (int(problem_id),)).fetchone()
        if not row:
            return None
        keys = set(row.keys())
        return {
            "sector": str(row["sector"] or row["category"] or "") if "sector" in keys else str(row["category"] or ""),
            "bug_category": str(row["bug_category"] or "") if "bug_category" in keys else "",
            "root_cause": str(row["root_cause"] or "") if "root_cause" in keys else "",
            "followup_question": str(row["followup_question"] or "") if "followup_question" in keys else "",
        }
    except Exception as exc:
        logger.debug("Post-solve details lookup skipped for real_world #%s: %s", problem_id, exc)
        return None
    finally:
        if conn:
            conn.close()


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


def fetch_user_profile(user_id: str, access_token: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not is_valid_user_id(user_id):
        return None

    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/user_profiles",
            params={"id": f"eq.{user_id}", "select": "id,username,score,streak,solves,tier"},
            headers=_supabase_headers(access_token=access_token),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                r = rows[0]
                return {
                    "id": r.get("id"),
                    "username": r.get("username", "Engineer"),
                    "score": int(r.get("score") or 0),
                    "streak": int(r.get("streak") or 0),
                    "solves": int(r.get("solves") or 0),
                    "tier": r.get("tier") or "free",
                    "source": "supabase",
                }
    except Exception as exc:
        logger.warning("Supabase fetch_user_profile failed: %s", exc)

    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, username, score, streak, solves, tier FROM user_profiles WHERE id = ?",
            (user_id,),
        )
        row = cursor.fetchone()
        if row:
            return {
                "id": row[0],
                "username": row[1],
                "score": int(row[2] or 0),
                "streak": int(row[3] or 0),
                "solves": int(row[4] or 0),
                "tier": row[5] or "free",
                "source": "sqlite",
            }
    except Exception as exc:
        logger.warning("SQLite fetch_user_profile failed: %s", exc)
    finally:
        if conn:
            conn.close()

    return None


def ensure_user_profile(user_id: str, username: Optional[str] = None) -> Dict[str, Any]:
    """Creates a default user_profiles row server-side (via service role) if one does not exist."""
    clean_name = _sanitize_username(username)
    profile = {
        "id": user_id,
        "username": clean_name,
        "streak": 0,
        "score": 0,
        "solves": 0,
        "tier": "free",
    }
    if is_valid_user_id(user_id):
        _upsert_supabase_profile(profile, access_token=None)
        _upsert_sqlite_profile(profile)
    return profile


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
        unique_pids = sorted(set(pids_by_mode[catalog_mode]))
        if not unique_pids:
            continue
        conn = None
        try:
            conn = get_catalog_connection(catalog_mode)
            placeholders = ",".join("?" for _ in unique_pids)
            rows = conn.execute(
                f"SELECT id, title, difficulty, category FROM problems WHERE id IN ({placeholders})",
                unique_pids,
            ).fetchall()
            for r_id, title, diff, cat in rows:
                meta_map[(catalog_mode, int(r_id))] = {
                    "title": str(title or f"Challenge #{r_id}"),
                    "difficulty": normalize_difficulty_label(diff, default="Medium"),
                    "category": str(cat or "General"),
                }
        except Exception as exc:
            logger.debug("SQLite metadata enrichment skipped for %s: %s", catalog_mode, exc)
        finally:
            if conn:
                conn.close()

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
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_profiles",
                params={
                    "id": f"eq.{clean_val}",
                    "select": "id,username,score,streak,solves,tier",
                    "limit": "1",
                },
                headers=_supabase_headers(use_service_role=use_srv),
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    rid = str(rows[0].get("id") or "")
                    if rid and not rid.startswith(("mock_", "test_")):
                        return rows[0]
        else:
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_profiles",
                params={
                    "username": f"eq.{clean_val}",
                    "select": "id,username,score,streak,solves,tier",
                    "order": "score.desc",
                    "limit": "5",
                },
                headers=_supabase_headers(use_service_role=use_srv),
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list):
                    for r in rows:
                        rid = str(r.get("id") or "")
                        if rid and not rid.startswith(("mock_", "test_")):
                            return r

            resp_all = _SUPABASE_HTTP.get(
                "/rest/v1/user_profiles",
                params={
                    "select": "id,username,score,streak,solves,tier",
                    "order": "score.desc",
                    "limit": "500",
                },
                headers=_supabase_headers(use_service_role=use_srv),
            )
            if resp_all.status_code == 200:
                rows = resp_all.json()
                target_lower = clean_val.lower()
                if isinstance(rows, list):
                    for r in rows:
                        rid = str(r.get("id") or "")
                        uname = str(r.get("username") or "").strip()
                        if rid and not rid.startswith(("mock_", "test_")) and uname.lower() == target_lower:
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
                SELECT id, username, score, streak, solves, tier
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
                SELECT id, username, score, streak, solves, tier
                FROM user_profiles
                WHERE LOWER(TRIM(username)) = LOWER(?)
                  AND id NOT LIKE 'mock_%'
                  AND id NOT LIKE 'test_%'
                ORDER BY score DESC
                LIMIT 1
                """,
                (clean_val,),
            )
        row = cursor.fetchone()
        if row:
            return {
                "id": row[0],
                "username": row[1],
                "score": row[2],
                "streak": row[3],
                "solves": row[4],
                "tier": row[5],
            }
    except Exception as exc:
        logger.warning("SQLite _lookup_public_user_row failed: %s", exc)
    finally:
        if conn:
            conn.close()

    return None


def _compute_user_global_rank(user_id: str, user_score: int) -> Tuple[int, int]:
    """Returns (1-based global rank, total ranked engineers) across Supabase/SQLite."""
    use_srv = has_supabase_service_key()
    try:
        resp = _SUPABASE_HTTP.get(
            "/rest/v1/user_profiles",
            params={
                "select": "id,score",
                "id": "not.like.mock_*",
                "order": "score.desc",
                "limit": "1000",
            },
            headers=_supabase_headers(use_service_role=use_srv),
        )
        if resp.status_code == 200:
            rows = resp.json()
            if isinstance(rows, list) and rows:
                clean_rows = [
                    r for r in rows
                    if r.get("id") and not str(r.get("id")).startswith(("mock_", "test_"))
                ]
                if clean_rows:
                    for idx, r in enumerate(clean_rows, start=1):
                        if str(r.get("id")) == user_id:
                            return idx, len(clean_rows)
                    higher = sum(1 for r in clean_rows if int(r.get("score") or 0) > user_score)
                    return higher + 1, len(clean_rows)
    except Exception as exc:
        logger.warning("Supabase _compute_user_global_rank failed: %s", exc)

    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT COUNT(*) FROM user_profiles
            WHERE id NOT LIKE 'mock_%' AND id NOT LIKE 'test_%' AND score > ?
            """,
            (int(user_score),),
        )
        higher = int((cursor.fetchone() or [0])[0] or 0)
        cursor.execute(
            "SELECT COUNT(*) FROM user_profiles WHERE id NOT LIKE 'mock_%' AND id NOT LIKE 'test_%'"
        )
        total = int((cursor.fetchone() or [0])[0] or 0)
        return higher + 1, max(total, higher + 1)
    except Exception as exc:
        logger.warning("SQLite _compute_user_global_rank failed: %s", exc)
        return 1, 1
    finally:
        if conn:
            conn.close()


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
    score_val = int(matched_row.get("score") or 0)
    solves_val = int(matched_row.get("solves") or 0)
    streak_val = int(matched_row.get("streak") or 0)
    tier_label = compute_rank_tier(score_val, matched_row.get("tier"))

    solve_rows = fetch_user_solve_history(uid, limit=1000) if is_valid_user_id(uid) else []
    activity = compute_activity_summary(solve_rows)
    ist_streak = compute_ist_streak_summary(solve_rows)
    recent_enriched = _enrich_recent_solves_metadata(solve_rows[:20])

    if matched_row.get("last_streak_date") is not None:
        effective_streak = get_effective_streak(streak_val, matched_row.get("last_streak_date"))
    elif solve_rows:
        effective_streak = int(ist_streak["current_streak"] or 0)
    else:
        effective_streak = 0

    unified_max = max(
        int(activity["max_streak"] or 0),
        int(ist_streak["max_streak"] or 0),
        int(matched_row.get("max_streak") or 0),
        effective_streak,
    )

    # Strictly return non-PII public fields (NEVER id, user_id, or email)
    return {
        "username": str(matched_row.get("username") or clean_name),
        "tier": tier_label,
        "score": score_val,
        "solves": max(solves_val, len(solve_rows)),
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
    display_name = str(matched_row.get("username") or "Engineer").strip() or "Engineer"
    score_val = int(matched_row.get("score") or 0)
    solves_val = int(matched_row.get("solves") or 0)
    streak_val = int(matched_row.get("streak") or 0)
    tier_label = compute_rank_tier(score_val, matched_row.get("tier"))

    rank_pos, total_ranked = _compute_user_global_rank(uid, score_val)

    solve_rows = fetch_user_solve_history(uid, limit=2000) if is_valid_user_id(uid) else []
    activity = compute_activity_summary(solve_rows)
    ist_streak = compute_ist_streak_summary(solve_rows)

    if matched_row.get("last_streak_date") is not None:
        effective_streak = get_effective_streak(streak_val, matched_row.get("last_streak_date"))
    elif solve_rows:
        effective_streak = int(ist_streak["current_streak"] or 0)
    else:
        effective_streak = 0

    best_streak = max(
        int(activity["max_streak"] or 0),
        int(ist_streak["max_streak"] or 0),
        int(matched_row.get("max_streak") or 0),
        effective_streak,
    )

    # Query catalog metadata once for problem totals, difficulty counts, categories, and tags
    problem_meta: Dict[int, Dict[str, Any]] = {}
    seen_titles: Set[str] = set()
    diff_totals: Dict[str, int] = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    total_problems = 0

    conn = None
    try:
        conn = get_catalog_connection("practice")
        rows = conn.execute(
            "SELECT id, title, difficulty, category, tags FROM problems ORDER BY id ASC"
        ).fetchall()
        for r_id, title, diff, cat, raw_tags in rows:
            pid = int(r_id)
            norm_diff = normalize_difficulty_label(diff, default="Medium")
            norm_cat = str(cat or "Algorithms").strip() or "Algorithms"
            parsed_tags: List[str] = []
            if isinstance(raw_tags, str):
                try:
                    loaded = json.loads(raw_tags)
                    if isinstance(loaded, list):
                        parsed_tags = [str(t).strip().lstrip("#") for t in loaded if str(t).strip()]
                except Exception:
                    parsed_tags = []
            elif isinstance(raw_tags, list):
                parsed_tags = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()]

            title_str = str(title or f"Challenge #{pid}").strip()
            problem_meta[pid] = {
                "title": title_str,
                "difficulty": norm_diff,
                "category": norm_cat,
                "tags": parsed_tags,
            }
            if title_str not in seen_titles:
                seen_titles.add(title_str)
                total_problems += 1
                diff_totals[norm_diff] = diff_totals.get(norm_diff, 0) + 1
    except Exception as exc:
        logger.warning("SQLite problem catalog load for public dossier failed: %s", exc)
    finally:
        if conn:
            conn.close()

    # Deduplicate user solves by problem_id preserving latest timestamp
    dedup_solves: List[Dict[str, Any]] = []
    seen_pids: Set[int] = set()
    for row in solve_rows:
        if row.get("problem_id") is None:
            continue
        pid = int(row["problem_id"])
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        dedup_solves.append(row)

    diff_solved: Dict[str, int] = {"Very Easy": 0, "Easy": 0, "Medium": 0, "Hard": 0}
    cat_counts: Dict[str, int] = {}
    tag_counts: Dict[str, int] = {}
    solved_challenges: List[Dict[str, Any]] = []
    earliest_ts: Optional[str] = None

    for row in dedup_solves:
        pid = int(row["problem_id"])
        solved_at = row.get("solved_at")
        if solved_at and (earliest_ts is None or str(solved_at) < str(earliest_ts)):
            earliest_ts = str(solved_at)

        meta = problem_meta.get(pid)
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
            "display_name": display_name,
            "initials": _make_initials(display_name),
            "rank": rank_pos,
            "total_ranked": total_ranked,
            "tier": tier_label,
            "score": score_val,
            "current_streak": effective_streak,
            "best_streak": best_streak,
            "solved_count": max(solves_val, len(solved_challenges)),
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
    try:
        payload = {
            "id": profile["id"],
            "username": _sanitize_username(profile["username"]),
            "streak": int(profile["streak"]),
            "score": int(profile["score"]),
            "solves": int(profile["solves"]),
            "tier": profile.get("tier", "free"),
            "last_active": datetime.now(timezone.utc).isoformat(),
        }
        resp = _SUPABASE_HTTP.post(
            "/rest/v1/user_profiles",
            params={"on_conflict": "id"},
            json=payload,
            headers=_supabase_headers(
                prefer="resolution=merge-duplicates,return=minimal",
                use_service_role=True,
            ),
        )
        return resp.status_code in (200, 201, 204)
    except Exception as exc:
        logger.warning("Supabase profile upsert failed: %s", exc)
        return False


def _upsert_sqlite_profile(profile: Dict[str, Any]) -> None:
    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO user_profiles (id, username, streak, max_streak, last_streak_date, score, solves, tier, last_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(id) DO UPDATE SET
                username = excluded.username,
                streak = excluded.streak,
                max_streak = MAX(COALESCE(user_profiles.max_streak, 0), COALESCE(excluded.max_streak, 0)),
                last_streak_date = COALESCE(excluded.last_streak_date, user_profiles.last_streak_date),
                score = excluded.score,
                solves = excluded.solves,
                tier = excluded.tier,
                last_active = CURRENT_TIMESTAMP
        """, (
            profile["id"],
            _sanitize_username(profile["username"]),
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
) -> None:
    """Persists solve record server-side via SUPABASE_SERVICE_ROLE_KEY + runtime_state.db."""
    if not is_valid_user_id(user_id):
        return
    norm_mode = normalize_mode(mode)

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
                    prefer="resolution=merge-duplicates,return=minimal",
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
                        prefer="resolution=merge-duplicates,return=minimal",
                        use_service_role=True,
                    ),
                )
            if resp.status_code not in (200, 201, 204):
                logger.warning(
                    "Supabase _save_problem_solve HTTP %s: %s",
                    resp.status_code,
                    (resp.text or "")[:200],
                )
        except Exception as exc:
            logger.warning("Supabase _save_problem_solve failed: %s", exc)

    conn = None
    try:
        conn = get_runtime_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO user_solves (user_id, mode, problem_id, best_points, best_grade, solved_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id, mode, problem_id) DO UPDATE SET
                best_points = MAX(user_solves.best_points, excluded.best_points),
                best_grade = excluded.best_grade,
                solved_at = CURRENT_TIMESTAMP
        """, (user_id, norm_mode, int(problem_id), int(best_points), best_grade))
        conn.commit()
    except Exception as exc:
        logger.warning("SQLite _save_problem_solve failed: %s", exc)
    finally:
        if conn:
            conn.close()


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
    existing = fetch_user_profile(user_id, access_token=access_token)

    curr_streak = existing["streak"] if existing else 0
    curr_score = existing["score"] if existing else 0
    curr_solves = existing["solves"] if existing else 0
    curr_tier = existing["tier"] if existing else "free"
    curr_max_streak = int(existing.get("max_streak") or 0) if existing else 0

    if existing and "last_streak_date" in existing:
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

    grade_label = patch_grade or "Refactor"
    prev_solve = None
    if problem_id is not None:
        try:
            prev_solve = _get_previous_solve(user_id, problem_id, access_token=access_token, mode=norm_mode)
        except TypeError:
            prev_solve = _get_previous_solve(user_id, problem_id, access_token=access_token)

    already_solved = prev_solve is not None
    upgraded_grade = False
    safe_daily_mult = 2 if int(daily_multiplier or 1) == 2 else 1

    if prev_solve is not None:
        # Strict XP idempotency: re-solving the same (user_id, mode, problem_id) awards 0 XP
        points_earned = 0
        new_solves = curr_solves
        new_score = curr_score
    else:
        new_solves = curr_solves + 1
        points_earned = calculate_solve_points(
            next_streak=new_streak,
            time_seconds=time_seconds,
            multiplier=multiplier,
        ) * safe_daily_mult
        new_score = curr_score + points_earned
        if problem_id is not None:
            try:
                _save_problem_solve(
                    user_id,
                    problem_id,
                    points_earned,
                    grade_label,
                    access_token=access_token,
                    mode=norm_mode,
                )
            except TypeError:
                _save_problem_solve(
                    user_id,
                    problem_id,
                    points_earned,
                    grade_label,
                    access_token=access_token,
                )

    updated_profile = {
        "id": user_id,
        "username": clean_name,
        "streak": new_streak,
        "current_streak": new_streak,
        "max_streak": new_max_streak,
        "last_streak_date": new_last_streak_date,
        "score": new_score,
        "solves": new_solves,
        "tier": curr_tier,
        "points_earned": points_earned,
        "already_solved": already_solved,
        "upgraded_grade": upgraded_grade,
    }

    if points_earned > 0 or not already_solved or new_streak != curr_streak:
        _upsert_sqlite_profile(updated_profile)
        cloud_ok = _upsert_supabase_profile(updated_profile)
        updated_profile["cloud_synced"] = cloud_ok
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

    updated_profile = {
        "id": user_id,
        "username": _sanitize_username(username or existing["username"]),
        "streak": 0,
        "score": existing["score"],
        "solves": existing["solves"],
        "tier": existing.get("tier", "free"),
    }
    _upsert_sqlite_profile(updated_profile)
    _upsert_supabase_profile(updated_profile, access_token=access_token)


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
    conn = None
    try:
        conn = get_catalog_connection(norm_mode)
        row = conn.execute(
            "SELECT title, difficulty, category FROM problems WHERE id = ?",
            (pid,),
        ).fetchone()
        if row:
            return {
                "title": str(row[0] or f"Challenge #{pid}"),
                "difficulty": normalize_difficulty_label(row[1], default="Medium"),
                "category": str(row[2] or "General"),
            }
    except Exception as exc:
        logger.debug("Catalog meta lookup failed for %s (%s): %s", pid, norm_mode, exc)
    finally:
        if conn:
            conn.close()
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
    norm_mode = normalize_mode(mode)
    sub_id = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    meta = (
        {"title": problem_title, "difficulty": normalize_difficulty_label(difficulty)}
        if problem_title and difficulty
        else _fetch_catalog_problem_meta(int(problem_id), norm_mode)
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
        "xp_awarded": max(0, int(xp_awarded or 0)),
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
                if resp.status_code not in (200, 201, 204) and _is_missing_supabase_table(
                    resp.status_code, resp.text, "user_submissions"
                ):
                    _SUPABASE_SUBMISSIONS_DISABLED = True
            except Exception as exc:
                logger.debug("Supabase record_submission_log skipped: %s", exc)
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
                            "mode": normalize_mode(r.get("mode")),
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
        except Exception as exc:
            logger.debug("Supabase fetch_user_submissions skipped: %s", exc)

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
                "mode": normalize_mode(r[1]),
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


def _aggregate_mode_solves_by_user(user_ids: List[str]) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {
        uid: {m: 0 for m in VALID_MODES} for uid in user_ids
    }
    if not user_ids:
        return out
    conn = None
    try:
        conn = get_runtime_connection()
        placeholders = ",".join("?" for _ in user_ids)
        rows = conn.execute(
            f"""
            SELECT user_id, COALESCE(mode, 'practice'), COUNT(*)
            FROM user_solves
            WHERE user_id IN ({placeholders})
            GROUP BY user_id, COALESCE(mode, 'practice')
            """,
            user_ids,
        ).fetchall()
        for uid, row_mode, cnt in rows:
            if uid in out:
                norm_m = normalize_mode(row_mode)
                out[uid][norm_m] = out[uid].get(norm_m, 0) + int(cnt or 0)
    except Exception as exc:
        logger.debug("Mode solve aggregation skipped: %s", exc)
    finally:
        if conn:
            conn.close()
    return out


def fetch_leaderboard_page(limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    """Returns real ranked users from Supabase / runtime SQLite with zero private PII or dummy rows."""
    safe_limit = min(100, max(1, int(limit)))
    safe_offset = max(0, int(offset))
    clean_rows: List[Dict[str, Any]] = []
    used_cloud = False

    if SUPABASE_URL and SUPABASE_KEY:
        try:
            use_srv = has_supabase_service_key()
            resp = _SUPABASE_HTTP.get(
                "/rest/v1/user_profiles",
                params={
                    "select": "id,username,score,streak,solves,tier",
                    "id": "not.like.mock_*",
                    "order": "score.desc,solves.desc",
                    "limit": "1000",
                },
                headers=_supabase_headers(use_service_role=use_srv),
            )
            if resp.status_code == 200:
                raw_rows = resp.json()
                if isinstance(raw_rows, list) and raw_rows:
                    used_cloud = True
                    clean_rows = [
                        {
                            "id": str(r["id"]),
                            "username": str(r.get("username") or "Engineer"),
                            "score": int(r.get("score") or 0),
                            "streak": int(r.get("streak") or 0),
                            "solves": int(r.get("solves") or 0),
                            "tier": compute_rank_tier(int(r.get("score") or 0), r.get("tier")),
                        }
                        for r in raw_rows
                        if r.get("id") and not str(r.get("id")).startswith(("mock_", "test_"))
                    ]
        except Exception as exc:
            logger.warning("Supabase fetch_leaderboard_page failed, falling back to SQLite: %s", exc)

    if not clean_rows and not used_cloud:
        conn = None
        try:
            conn = get_runtime_connection()
            rows = conn.execute(
                """
                SELECT id, username, score, streak, solves, tier
                FROM user_profiles
                WHERE id NOT LIKE 'mock_%' AND id NOT LIKE 'test_%'
                ORDER BY score DESC, solves DESC
                LIMIT 1000
                """
            ).fetchall()
            clean_rows = [
                {
                    "id": str(r[0]),
                    "username": str(r[1] or "Engineer"),
                    "score": int(r[2] or 0),
                    "streak": int(r[3] or 0),
                    "solves": int(r[4] or 0),
                    "tier": compute_rank_tier(int(r[2] or 0), r[5]),
                }
                for r in rows
            ]
        except Exception as exc:
            logger.warning("SQLite fetch_leaderboard_page failed: %s", exc)
        finally:
            if conn:
                conn.close()

    clean_rows.sort(key=lambda item: (-item["score"], -item["solves"], item["username"].lower()))
    total_count = len(clean_rows)
    page_slice = clean_rows[safe_offset : safe_offset + safe_limit]
    mode_counts = _aggregate_mode_solves_by_user([r["id"] for r in page_slice])

    entries: List[Dict[str, Any]] = []
    for idx, row in enumerate(page_slice, start=safe_offset + 1):
        uid = row["id"]
        mc = mode_counts.get(uid, {m: 0 for m in VALID_MODES})
        total_solved = max(
            row["solves"],
            mc["practice"] + mc["interview"] + mc["real_world"],
        )
        entries.append({
            "rank": idx,
            "id": uid,
            "user_id": uid,
            "username": row["username"],
            "display_name": row["username"],
            "score": row["score"],
            "total_xp": row["score"],
            "solves": total_solved,
            "total_solved": total_solved,
            "practice_solved": mc["practice"],
            "interview_solved": mc["interview"],
            "real_world_solved": mc["real_world"],
            "streak": row["streak"],
            "current_streak": row["streak"],
            "tier": row["tier"],
        })

    return {
        "total": total_count,
        "limit": safe_limit,
        "offset": safe_offset,
        "leaderboard": entries,
    }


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
        conn = None
        try:
            conn = get_catalog_connection(mode_name)
            seen_titles: Set[str] = set()
            target_map = diff_maps[mode_name]
            for pid, title, raw_diff in conn.execute(
                "SELECT id, title, difficulty FROM problems ORDER BY id ASC"
            ).fetchall():
                norm_d = normalize_difficulty_label(raw_diff, default="Medium")
                target_map[int(pid)] = norm_d
                if count_for_totals:
                    t_key = str(title or pid).strip()
                    if t_key not in seen_titles:
                        seen_titles.add(t_key)
                        diff_totals[norm_d] = diff_totals.get(norm_d, 0) + 1
        except Exception as exc:
            logger.debug("Catalog diff summary skipped for %s: %s", mode_name, exc)
        finally:
            if conn:
                conn.close()

    seen_pairs: Set[Tuple[str, int]] = set()
    for row in solve_rows:
        pid = int(row.get("problem_id") or 0)
        if pid <= 0:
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


def fetch_profile_me_bundle(
    user_id: str,
    username: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Builds the authoritative authenticated /api/profile/me payload."""
    profile = fetch_user_profile(user_id=user_id, access_token=access_token)
    if not profile:
        profile = ensure_user_profile(user_id=user_id, username=username)

    solve_rows = fetch_user_solve_history(user_id=user_id, access_token=access_token, limit=2000)
    submissions = fetch_user_submissions(user_id=user_id, limit=50)
    activity = compute_activity_summary(solve_rows)
    ist_streak = compute_ist_streak_summary(solve_rows)

    if profile.get("last_streak_date") is not None:
        effective_streak = get_effective_streak(
            int(profile.get("streak") or 0),
            profile.get("last_streak_date"),
        )
    elif solve_rows:
        effective_streak = int(ist_streak["current_streak"] or 0)
    else:
        effective_streak = 0

    max_streak = max(
        int(activity.get("max_streak") or 0),
        int(ist_streak.get("max_streak") or 0),
        int(profile.get("max_streak") or 0),
        effective_streak,
    )
    score_val = int(profile.get("score") or 0)
    mode_counts, diff_breakdown = _build_difficulty_breakdown_and_totals(solve_rows)
    total_solved = max(
        int(profile.get("solves") or 0),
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

    display_name = str(profile.get("username") or _sanitize_username(username))
    tier_label = compute_rank_tier(score_val, profile.get("tier"))

    return {
        "identity": {
            "id": user_id,
            "username": display_name,
            "display_name": display_name,
            "initials": _make_initials(display_name),
            "tier": tier_label,
            "rank": rank_pos,
            "total_ranked": total_ranked,
        },
        "id": user_id,
        "username": display_name,
        "display_name": display_name,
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
        "recent_solves": solve_rows[:20],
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
    except Exception as exc:
        logger.debug("Supabase session fetch skipped: %s", exc)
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
        if resp.status_code not in (200, 201, 204) and _is_missing_supabase_table(
            resp.status_code, resp.text, "interview_sessions"
        ):
            _SUPABASE_SESSIONS_DISABLED = True
    except Exception as exc:
        logger.debug("Supabase session upsert skipped: %s", exc)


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
    limit_sec = int(time_limit_seconds or get_interview_time_limit_seconds(pid, norm_mode))
    now_utc = datetime.now(timezone.utc)

    # Check existing active session in runtime SQLite (and Supabase)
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
    """Opens language_variants.db with busy_timeout=10000 and WAL mode enabled."""
    db_path = Path(LANGUAGE_VARIANTS_DB_PATH)
    resolved_key = str(db_path.resolve())
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    if resolved_key not in _LANG_VARIANTS_WAL_INITIALIZED_PATHS:
        with _LANG_VARIANTS_INIT_LOCK:
            if resolved_key not in _LANG_VARIANTS_WAL_INITIALIZED_PATHS:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                _LANG_VARIANTS_WAL_INITIALIZED_PATHS.add(resolved_key)
    return conn


def ensure_language_variants_db() -> None:
    """Initializes the local SQLite translation cache table in WAL mode if missing."""
    with _LANG_VARIANTS_INIT_LOCK:
        conn = sqlite3.connect(LANGUAGE_VARIANTS_DB_PATH, timeout=10.0)
        try:
            conn.execute("PRAGMA busy_timeout=10000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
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
            _LANG_VARIANTS_WAL_INITIALIZED_PATHS.add(str(Path(LANGUAGE_VARIANTS_DB_PATH).resolve()))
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
            logger.info("Supabase problem_translations table unavailable; using local SQLite translation cache.")
    except Exception as exc:
        logger.debug("Supabase translation read skipped: %s", exc)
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
            logger.info("Supabase problem_translations table unavailable; skipping cloud write.")
    except Exception as exc:
        logger.debug("Supabase translation write skipped: %s", exc)
    return False
