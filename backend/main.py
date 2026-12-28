from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, Deque, Set, Tuple, List
import hashlib
import html
import io
import ipaddress
import json
import logging
import os
import sqlite3
import threading
import time
import tokenize

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import Body, FastAPI, HTTPException, Query, Header, BackgroundTasks, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

try:
    import sentry_sdk
except ImportError:
    sentry_sdk = None  # type: ignore[assignment]

_IGNORED_SENTRY_HTTP_STATUSES = frozenset((400, 401, 403, 404, 422))
_SENSITIVE_HEADER_KEYS = frozenset(("authorization", "cookie", "x-api-key", "x-goog-api-key"))


def _sentry_before_send(event: Dict[str, Any], hint: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Drops routine client HTTP errors and strips sensitive auth/API-key headers."""
    exc_info = hint.get("exc_info") if isinstance(hint, dict) else None
    if exc_info and len(exc_info) >= 2 and exc_info[1] is not None:
        exc_val = exc_info[1]
        if isinstance(exc_val, (HTTPException, StarletteHTTPException)):
            if getattr(exc_val, "status_code", None) in _IGNORED_SENTRY_HTTP_STATUSES:
                return None

    status_code = (
        event.get("contexts", {}).get("response", {}).get("status_code")
        if isinstance(event, dict)
        else None
    )
    if status_code in _IGNORED_SENTRY_HTTP_STATUSES:
        return None

    req_data = event.get("request") if isinstance(event, dict) else None
    if isinstance(req_data, dict):
        req_data.pop("data", None)
        headers = req_data.get("headers")
        if isinstance(headers, dict):
            for hk in list(headers.keys()):
                if str(hk).lower() in _SENSITIVE_HEADER_KEYS:
                    headers[hk] = "[Filtered]"
    return event


_SENTRY_DSN = (os.getenv("SENTRY_DSN") or "").strip()
if sentry_sdk is not None and _SENTRY_DSN:
    sentry_sdk.init(
        dsn=_SENTRY_DSN,
        environment=(os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "production").strip().lower(),
        traces_sample_rate=0.0,
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "stack_frame_variables": {"mode": "denylist"},
        },
        before_send=_sentry_before_send,
    )

from schemas import (
    SubmitPatchRequest,
    RunCodeRequest,
    HintRequest,
    ReviewPatchRequest,
    StartSessionRequest,
    ProfileUpdateRequest,
    GenerateAIProblemRequest,
)
from database import (
    init_db,
    normalize_mode,
    normalize_ai_language,
    normalize_ai_wildcard,
    is_unranked_ai_entry,
    UsernameConflictError,
    get_catalog_connection,
    get_cached_catalog_snapshot,
    fetch_catalog_problem_by_id,
    list_catalog_problems_snapshot,
    fetch_daily_catalog_problem,
    fetch_categories_summary,
    fetch_random_problem,
    fetch_problem_eval_data,
    fetch_problem_hint,
    fetch_real_world_post_solve_details,
    fetch_user_profile,
    ensure_user_profile,
    update_user_profile_settings,
    fetch_user_solve_history,
    compute_activity_summary,
    compute_ist_streak_summary,
    compute_unified_streak,
    get_effective_streak,
    fetch_public_profile_by_username,
    fetch_public_profile_dossier,
    record_user_solve,
    record_unranked_ai_solve,
    reset_user_streak,
    fetch_top_leaderboard,
    fetch_leaderboard_page,
    fetch_leaderboard_page_with_cache_status,
    invalidate_leaderboard_cache,
    fetch_profile_me_bundle,
    reconcile_user_xp_and_solves,
    record_submission_log,
    start_or_get_interview_session,
    get_valid_active_interview_session,
    get_interview_time_limit_seconds,
    get_interview_session_for_submit,
    finalize_interview_session,
    acquire_user_submit_lock,
    _parse_utc_dt,
    INTERVIEW_GRACE_SECONDS,
    VALID_MODES,
    fetch_unseen_ai_problem,
    claim_next_unseen_ai_problem_rpc,
    save_ai_problem_to_pool,
    fetch_guest_pool_ai_problem,
    fetch_ai_problem_by_id,
    mark_ai_problem_seen,
    has_supabase_service_key,
    SupabaseAuthUnavailableError,
    verify_supabase_token,
    validate_category_filter,
    validate_difficulty_filter,
    validate_sector_filter,
    validate_bug_category_filter,
    normalize_difficulty_label,
    DIFFICULTY_ORDER,
)
from runner import (
    SandboxUnavailableError,
    _resolve_language_config,
    capture_service_exception,
    evaluate_patch,
    normalize_language_key,
    run_custom_code,
    strip_language_comments,
    validate_minimal_patch,
)
from translator import get_cached_translation, get_or_translate_problem_code_async
from ai_generator import GeminiQuotaExhaustedError, generate_ai_bug_challenge, review_user_patch

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

DB_PATH = "problems.db"

# Thread-safe rate limiters (protects OnlineCompiler & Gemini quotas)
_RUN_RATE_LOCK = threading.Lock()
_RUN_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_RUN_MIN_INTERVAL_SEC = 1.2
_RUN_MAX_PER_MIN = 25

_AI_RATE_LOCK = threading.Lock()
_AI_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_AI_MIN_INTERVAL_SEC = 4.0
_AI_MAX_PER_MIN = 12

_AI_LIVE_USER_MIN_LOCK = threading.Lock()
_AI_LIVE_USER_MIN_BUCKETS: Dict[str, Deque[float]] = {}
_AI_LIVE_USER_MAX_PER_MIN = 5

# Daily quota for live Gemini AI synthesis (per-user UTC day cap + optional global cap)
_AI_LIVE_LOCK = threading.Lock()
_AI_LIVE_DAILY_BUCKETS: Dict[str, Deque[float]] = {}
_AI_LIVE_GLOBAL_BUCKET: Deque[float] = deque()
_AI_LIVE_WINDOW_SEC = 86400.0
_AI_LIVE_USER_DAILY_LIMIT = 10
_AI_LIVE_GLOBAL_DAILY_LIMIT = 0


def _get_ai_daily_user_cap() -> int:
    raw = (os.getenv("AI_DAILY_USER_CAP") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return _AI_LIVE_USER_DAILY_LIMIT


def _get_ai_daily_global_cap() -> int:
    raw = (os.getenv("AI_DAILY_GLOBAL_CAP") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return _AI_LIVE_GLOBAL_DAILY_LIMIT

_HINT_RATE_LOCK = threading.Lock()
_HINT_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_HINT_MIN_INTERVAL_SEC = 1.5
_HINT_MAX_PER_MIN = 20

_REVIEW_RATE_LOCK = threading.Lock()
_REVIEW_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_REVIEW_MIN_INTERVAL_SEC = 2.0
_REVIEW_MAX_PER_MIN = 15

_SUBMIT_RATE_LOCK = threading.Lock()
_SUBMIT_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_SUBMIT_MIN_INTERVAL_SEC = 2.0
_SUBMIT_MAX_PER_MIN = 15

_PUBLIC_PROFILE_RATE_LOCK = threading.Lock()
_PUBLIC_PROFILE_RATE_BUCKETS: Dict[str, Deque[float]] = {}
_PUBLIC_PROFILE_MIN_INTERVAL_SEC = 0.0
_PUBLIC_PROFILE_MAX_PER_MIN = 60

# Bounded server-side solve-start tracker (prevents client-forged time_seconds speed bonuses)
_SOLVE_START_LOCK = threading.Lock()
_SOLVE_START_MAX_SIZE = 5000
_solve_start_times: "OrderedDict[Tuple[str, str, int], float]" = OrderedDict()
_DEFAULT_NO_BONUS_SECONDS = 60
_MAX_SOLVE_ELAPSED_SECONDS = 3600

# Single-flight lock so at most 1 background AI refill runs at a time
_AI_REFILL_LOCK = threading.Lock()
_AI_POOL_MIN_BUFFER = 10

# Thread-safe bounded LRU cache for AI problems (fast server-side lookup for /submit-patch & /get-hint)
_AI_CACHE_LOCK = threading.Lock()
_AI_CACHE_MAX_SIZE = 200
_ai_problems_cache: "OrderedDict[int, Dict[str, Any]]" = OrderedDict()

# Category summary cache keyed by mode with 60s TTL
_categories_cache: Dict[str, Dict[str, Any]] = {}
_categories_cache_ts: Dict[str, float] = {}
_CATEGORIES_CACHE_TTL = 60.0


def _cache_ai_problem(problem: Optional[Dict[str, Any]]) -> None:
    if not problem or "id" not in problem:
        return
    try:
        pid = int(problem["id"])
    except (TypeError, ValueError):
        return
    with _AI_CACHE_LOCK:
        _ai_problems_cache[pid] = problem
        _ai_problems_cache.move_to_end(pid)
        while len(_ai_problems_cache) > _AI_CACHE_MAX_SIZE:
            _ai_problems_cache.popitem(last=False)


def _get_cached_ai_problem(problem_id: int) -> Optional[Dict[str, Any]]:
    with _AI_CACHE_LOCK:
        prob = _ai_problems_cache.get(problem_id)
        if prob is not None:
            _ai_problems_cache.move_to_end(problem_id)
        return prob


def _record_solve_start(actor_key: str, problem_id: Any, mode: str = "practice") -> None:
    try:
        pid = int(problem_id)
    except (TypeError, ValueError):
        return
    key = (actor_key, normalize_mode(mode), pid)
    now = time.monotonic()
    with _SOLVE_START_LOCK:
        _solve_start_times[key] = now
        _solve_start_times.move_to_end(key)
        while len(_solve_start_times) > _SOLVE_START_MAX_SIZE:
            _solve_start_times.popitem(last=False)


def _consume_solve_elapsed_seconds(
    primary_key: str,
    problem_id: int,
    fallback_key: Optional[str] = None,
    mode: str = "practice",
    client_active_seconds: Optional[int] = None,
    consume: bool = True,
) -> Tuple[int, int]:
    """Returns (recorded_elapsed_seconds, bonus_elapsed_seconds) bounded to <=3600s.

    Server-measured start timestamp strictly gates speed-bonus eligibility (<2s or missing => 60s),
    preventing client speed-bonus spoofing while honoring paused client active time for display telemetry
    and capping runaway idle wall-clock time at _MAX_SOLVE_ELAPSED_SECONDS (3600s).
    """
    now = time.monotonic()
    norm_mode = normalize_mode(mode)
    safe_client: Optional[int] = None
    if client_active_seconds is not None:
        try:
            parsed_client = int(client_active_seconds)
            if parsed_client >= 1:
                safe_client = min(_MAX_SOLVE_ELAPSED_SECONDS, parsed_client)
        except (TypeError, ValueError):
            safe_client = None

    started_at: Optional[float] = None
    with _SOLVE_START_LOCK:
        for key in (
            (primary_key, norm_mode, problem_id),
            (fallback_key, norm_mode, problem_id) if fallback_key else None,
        ):
            if key and key in _solve_start_times:
                started_at = _solve_start_times.pop(key) if consume else _solve_start_times[key]
                break

    if started_at is None:
        recorded = safe_client if safe_client is not None else _DEFAULT_NO_BONUS_SECONDS
        return recorded, _DEFAULT_NO_BONUS_SECONDS

    elapsed = max(0.0, now - started_at)
    if elapsed < 2.0:
        return _DEFAULT_NO_BONUS_SECONDS, _DEFAULT_NO_BONUS_SECONDS

    server_capped = min(_MAX_SOLVE_ELAPSED_SECONDS, max(2, int(round(elapsed))))
    recorded = min(server_capped, safe_client) if safe_client is not None else server_capped
    return recorded, server_capped


def _scan_python_comment_cols(lines: list[str]) -> Dict[int, int]:
    """String- and triple-quote-aware fallback scanner for # comments when tokenize fails mid-file."""
    comment_cols: Dict[int, int] = {}
    triple_delim: Optional[str] = None

    for row_idx, line in enumerate(lines, start=1):
        i = 0
        n = len(line)
        single_delim: Optional[str] = None
        while i < n:
            ch = line[i]
            if triple_delim is not None:
                if ch == "\\":
                    i += 2
                    continue
                if line.startswith(triple_delim, i):
                    triple_delim = None
                    i += 3
                    continue
                i += 1
                continue

            if single_delim is not None:
                if ch == "\\":
                    i += 2
                    continue
                if ch == single_delim:
                    single_delim = None
                i += 1
                continue

            if line.startswith("'''", i) or line.startswith('"""', i):
                triple_delim = line[i : i + 3]
                i += 3
                continue
            if ch in ("'", '"'):
                single_delim = ch
                i += 1
                continue
            if ch == "#":
                comment_cols[row_idx] = i
                break
            i += 1

    return comment_cols


def _strip_python_comments(code: str, language: str = "python") -> str:
    """Safely strip ALL Python # comments via tokenize (with lexer fallback) without corrupting string literals."""
    if not isinstance(code, str) or not code.strip():
        return code
    if (language or "python").strip().lower() not in ("python", "python3"):
        return code

    working = code
    if "\n" not in working and "\\n" in working:
        working = working.replace("\\r\\n", "\n").replace("\\n", "\n")

    lines = working.splitlines()
    comment_cols: Dict[int, int] = {}
    tokenize_ok = True
    try:
        for tok in tokenize.generate_tokens(io.StringIO(working).readline):
            if tok.type == tokenize.COMMENT:
                row = tok.start[0]
                if row not in comment_cols or tok.start[1] < comment_cols[row]:
                    comment_cols[row] = tok.start[1]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        tokenize_ok = False

    if not tokenize_ok:
        scanned_cols = _scan_python_comment_cols(lines)
        for row, col in scanned_cols.items():
            if row not in comment_cols:
                comment_cols[row] = col

    if not comment_cols:
        return working

    orig_compiles = False
    try:
        compile(working, "solution.py", "exec")
        orig_compiles = True
    except SyntaxError:
        orig_compiles = False

    cleaned_lines = []
    last_dropped_comment = False
    for idx, line in enumerate(lines, start=1):
        col = comment_cols.get(idx)
        if col is not None:
            prefix = line[:col].rstrip()
            if not prefix:
                last_dropped_comment = True
                continue
            cleaned_lines.append(prefix)
            last_dropped_comment = False
        else:
            stripped = line.rstrip()
            if not stripped and (not cleaned_lines or cleaned_lines[-1] == "" or last_dropped_comment):
                last_dropped_comment = False
                continue
            cleaned_lines.append(stripped)
            last_dropped_comment = False

    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()

    cleaned = "\n".join(cleaned_lines)
    if (working.endswith("\n") or code.endswith("\n")) and cleaned:
        cleaned += "\n"

    if orig_compiles:
        try:
            compile(cleaned, "solution.py", "exec")
        except SyntaxError:
            return working
    return cleaned


def _build_locked_interview_payload(
    problem: Dict[str, Any],
    language: str = "python",
    auth_required: bool = False,
) -> Dict[str, Any]:
    """Metadata-only payload for locked Interview Mode problems until /api/sessions/start is called."""
    pid = int(problem["id"])
    raw_tags = problem.get("tags") or []
    if isinstance(raw_tags, str):
        try:
            raw_tags = json.loads(raw_tags) or []
        except Exception:
            raw_tags = []
    tests = problem.get("test_cases") or []
    if isinstance(tests, str):
        try:
            tests = json.loads(tests) or []
        except Exception:
            tests = []
    return {
        "id": pid,
        "title": problem.get("title") or f"Challenge #{pid}",
        "description": "",
        "difficulty": normalize_difficulty_label(problem.get("difficulty"), default="Medium"),
        "category": problem.get("category") or "General",
        "tags": raw_tags if isinstance(raw_tags, list) else [],
        "language": language or "python",
        "buggy_code": "",
        "test_cases": [],
        "test_count": len(tests) if isinstance(tests, list) else 0,
        "hint": None,
        "locked": True,
        "session_required": True,
        "auth_required": bool(auth_required),
        "time_limit_seconds": get_interview_time_limit_seconds(pid, "interview"),
        "mode": "interview",
    }


def _sanitize_problem_for_client(problem: Dict[str, Any]) -> Dict[str, Any]:
    """Strips hidden grading test cases and comments from starter code."""
    all_tests = problem.get("test_cases") or []
    if not isinstance(all_tests, list):
        all_tests = []
    sanitized = dict(problem)
    sanitized.pop("fixed_code", None)
    sanitized.pop("root_cause", None)
    lang = sanitized.get("language", "python") or "python"
    if isinstance(sanitized.get("buggy_code"), str):
        sanitized["buggy_code"] = strip_language_comments(sanitized["buggy_code"], lang)
    if isinstance(sanitized.get("starter_code"), dict):
        cleaned_starter = dict(sanitized["starter_code"])
        for k, v in list(cleaned_starter.items()):
            if isinstance(v, str):
                cleaned_starter[k] = strip_language_comments(v, k)
        sanitized["starter_code"] = cleaned_starter
    sanitized["test_count"] = len(all_tests)
    sanitized["test_cases"] = all_tests[:1]
    return sanitized


_INTERNAL_PROXY_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _parse_valid_ip(raw_val: Optional[str]) -> Optional[ipaddress._BaseAddress]:
    """Parses and validates an IPv4/IPv6 string (stripping whitespace/ports), returning None if invalid."""
    if not raw_val or not isinstance(raw_val, str):
        return None
    candidate = raw_val.strip()
    if not candidate or len(candidate) > 128:
        return None
    if candidate.startswith("["):
        end_bracket = candidate.find("]")
        if end_bracket == -1:
            return None
        candidate = candidate[1:end_bracket]
    elif candidate.count(":") == 1 and "." in candidate:
        # IPv4:port format -> strip port
        candidate = candidate.split(":", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_internal_proxy_ip(ip_obj: ipaddress._BaseAddress) -> bool:
    return (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or any(ip_obj in net for net in _INTERNAL_PROXY_NETWORKS)
    )


def _get_client_ip(request: Request) -> str:
    """
    Extracts and validates the real visitor IP behind Cloudflare + Render:
    1. CF-Connecting-IP (Cloudflare edge header)
    2. True-Client-IP
    3. X-Forwarded-For (right-to-left first valid non-internal IP, else last valid IP)
    4. request.client.host
    """
    for header_name in ("cf-connecting-ip", "true-client-ip"):
        parsed = _parse_valid_ip(request.headers.get(header_name))
        if parsed is not None:
            return str(parsed)

    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        valid_hops = []
        for part in forwarded.split(","):
            parsed = _parse_valid_ip(part)
            if parsed is not None:
                valid_hops.append(parsed)
        for hop in reversed(valid_hops):
            if not _is_internal_proxy_ip(hop):
                return str(hop)
        if valid_hops:
            return str(valid_hops[-1])

    client_host = request.client.host if request.client else None
    parsed_host = _parse_valid_ip(client_host)
    if parsed_host is not None:
        return str(parsed_host)
    return (client_host or "unknown").strip()[:64] or "unknown"


def _check_bucket_rate_limit(
    lock: threading.Lock,
    buckets: Dict[str, Deque[float]],
    client_ip: str,
    min_interval: float,
    max_per_min: int,
    wait_msg: str,
    cap_msg: str,
) -> None:
    now = time.monotonic()
    with lock:
        if len(buckets) > 5000:
            stale = [ip for ip, dq in buckets.items() if not dq or (now - dq[-1]) > 120]
            for ip in stale:
                buckets.pop(ip, None)

        bucket = buckets.setdefault(client_ip, deque())
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()

        if bucket and (now - bucket[-1]) < min_interval:
            raise HTTPException(status_code=429, detail=wait_msg)

        if len(bucket) >= max_per_min:
            raise HTTPException(status_code=429, detail=cap_msg)

        bucket.append(now)


def _check_live_ai_quota(client_ip: str, verified_uid: Optional[str]) -> Tuple[str, Optional[float]]:
    """Enforces per-user UTC daily cap (AI_DAILY_USER_CAP=10) and optional global cap (AI_DAILY_GLOBAL_CAP)."""
    if not verified_uid:
        raise HTTPException(
            status_code=401,
            detail="Sign in required to generate AI bugs.",
        )

    user_cap = _get_ai_daily_user_cap()
    global_cap = _get_ai_daily_global_cap()
    now_utc = datetime.now(timezone.utc)
    utc_day = now_utc.strftime("%Y-%m-%d")
    now_mono = time.monotonic()
    actor_key = f"u:{verified_uid}:{utc_day}"

    with _AI_LIVE_LOCK:
        if len(_AI_LIVE_DAILY_BUCKETS) > 5000:
            stale = [
                k for k in _AI_LIVE_DAILY_BUCKETS.keys()
                if not k.endswith(f":{utc_day}")
            ]
            for k in stale:
                _AI_LIVE_DAILY_BUCKETS.pop(k, None)

        utc_midnight_ts = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        while _AI_LIVE_GLOBAL_BUCKET and _AI_LIVE_GLOBAL_BUCKET[0] < utc_midnight_ts:
            _AI_LIVE_GLOBAL_BUCKET.popleft()
        if global_cap > 0 and len(_AI_LIVE_GLOBAL_BUCKET) >= global_cap:
            raise HTTPException(
                status_code=429,
                detail="Daily live AI generation capacity reached. Try again tomorrow or solve from the main catalog.",
            )

        bucket = _AI_LIVE_DAILY_BUCKETS.setdefault(actor_key, deque())
        while bucket and (now_mono - bucket[0]) > _AI_LIVE_WINDOW_SEC:
            bucket.popleft()

        if len(bucket) >= user_cap:
            raise HTTPException(
                status_code=429,
                detail=f"Daily AI bug limit reached ({user_cap}/day). Try again tomorrow or solve from the main catalog.",
            )

        bucket.append(now_mono)
        global_ts: Optional[float] = None
        if global_cap > 0:
            global_ts = now_utc.timestamp()
            _AI_LIVE_GLOBAL_BUCKET.append(global_ts)
        return actor_key, global_ts


def _rollback_live_ai_quota(quota_key: str, global_ts: Optional[float]) -> None:
    with _AI_LIVE_LOCK:
        bucket = _AI_LIVE_DAILY_BUCKETS.get(quota_key)
        if bucket:
            bucket.pop()
        if global_ts is not None:
            try:
                _AI_LIVE_GLOBAL_BUCKET.remove(global_ts)
            except ValueError:
                pass


def _extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip() or None
    return parts[0].strip() or None


def _require_verified_user(
    authorization: Optional[str],
    missing_detail: str = "Missing access token.",
) -> Tuple[Dict[str, Any], str]:
    """Strictly verifies Supabase JWT and returns (verified_user, raw_token) or raises 401/503."""
    token = _extract_bearer_token(authorization)
    if not token:
        raise HTTPException(status_code=401, detail=missing_detail)
    try:
        user = verify_supabase_token(token)
    except SupabaseAuthUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Authentication service temporarily unavailable. Please retry.",
        )
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired access token.")
    return user, token


def _get_optional_verified_user(authorization: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Verifies optional JWT when present; returns (None, None) for unauthenticated guests."""
    token = _extract_bearer_token(authorization)
    if not token:
        return None, None
    try:
        user = verify_supabase_token(token)
    except SupabaseAuthUnavailableError as exc:
        logger.warning("Optional auth verification skipped due to Supabase outage: %s", exc)
        return None, None
    if not user:
        return None, None
    return user, token


def _parse_exclude_ids(raw: Optional[str]) -> Set[int]:
    if not raw:
        return set()
    ids: Set[int] = set()
    for part in raw.split(",")[:100]:
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def _validate_filters_or_400(
    category: Optional[str],
    difficulty: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    try:
        return validate_category_filter(category), validate_difficulty_filter(difficulty)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


_IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _get_daily_window_ist() -> Tuple[str, str, str]:
    ist_now = datetime.now(_IST_TZ)
    date_ist = ist_now.strftime("%Y-%m-%d")
    next_ist_midnight = (ist_now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    resets_at_utc = next_ist_midnight.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    resets_at_ist = next_ist_midnight.isoformat()
    return date_ist, resets_at_utc, resets_at_ist


def _get_daily_problem(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Deterministically picks today's Hard (or fallback all-catalog) daily bug via SHA-256 of IST date."""
    ist_date_str, _, _ = _get_daily_window_ist()
    rows = conn.execute(
        "SELECT id FROM problems WHERE LOWER(COALESCE(difficulty, '')) = 'hard' ORDER BY id ASC"
    ).fetchall()
    if not rows:
        rows = conn.execute("SELECT id FROM problems ORDER BY id ASC").fetchall()
    if not rows:
        return None

    candidate_ids = [int(r[0]) for r in rows]
    idx = int(hashlib.sha256(ist_date_str.encode("utf-8")).hexdigest(), 16) % len(candidate_ids)
    daily_id = candidate_ids[idx]

    row = conn.execute(
        "SELECT id, title, difficulty, category, tags FROM problems WHERE id = ?",
        (daily_id,),
    ).fetchone()
    if not row:
        return None

    raw_tags = row[4]
    if isinstance(raw_tags, str):
        try:
            parsed_tags = json.loads(raw_tags) or []
        except Exception:
            parsed_tags = []
    else:
        parsed_tags = raw_tags or []

    return {
        "id": int(row[0]),
        "title": str(row[1] or f"Challenge #{daily_id}"),
        "difficulty": normalize_difficulty_label(row[2], default="Hard"),
        "category": str(row[3] or "General"),
        "tags": parsed_tags[:4] if isinstance(parsed_tags, list) else [],
    }


def _to_ist_date_str(raw_ts: str) -> Optional[str]:
    cleaned = str(raw_ts or "").strip()
    if not cleaned:
        return None
    try:
        iso_str = cleaned.replace(" ", "T")
        if iso_str.endswith("Z"):
            iso_str = iso_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IST_TZ).strftime("%Y-%m-%d")
    except Exception:
        return cleaned[:10] if len(cleaned) >= 10 else None


def _has_solved_daily_today(
    user_id: Optional[str],
    daily_id: Optional[int],
    ist_date_str: str,
    access_token: Optional[str] = None,
) -> bool:
    if not user_id or daily_id is None:
        return False
    try:
        solve_history = fetch_user_solve_history(user_id, access_token=access_token, limit=500)
        for item in solve_history:
            if int(item.get("problem_id") or 0) == int(daily_id):
                solved_at = str(item.get("solved_at") or "").strip()
                if not solved_at:
                    return True
                if _to_ist_date_str(solved_at) == ist_date_str:
                    return True
    except Exception as exc:
        logger.warning("Daily challenge solve history check failed (%s): %s", type(exc).__name__, exc)
        return False
    return False


def ensure_db_indexes() -> None:
    """Pre-warms read-only catalog caches strictly in memory at startup."""
    for catalog_mode in VALID_MODES:
        try:
            get_cached_catalog_snapshot(catalog_mode)
        except Exception as exc:
            logger.warning("Could not pre-warm %s catalog cache: %s", catalog_mode, exc)


def _bg_refill_ai_pool(category: Optional[str], difficulty: Optional[str]) -> None:
    """Single-flight background refill: adds 1 verified AI bug into Supabase without blocking users."""
    if not has_supabase_service_key():
        return
    if not _AI_REFILL_LOCK.acquire(blocking=False):
        return
    try:
        new_prob = generate_ai_bug_challenge(category=category, difficulty=difficulty)
        _cache_ai_problem(new_prob)
        _categories_cache.clear()
        _categories_cache_ts.clear()
    except Exception as exc:
        logger.warning("Background AI pool refill failed: %s", exc)
        capture_service_exception(exc, service="gemini_pool_refill")
    finally:
        _AI_REFILL_LOCK.release()


def _bg_mark_seen(user_id: Optional[str], problem_id: int, access_token: Optional[str]) -> None:
    try:
        mark_ai_problem_seen(user_id=user_id, problem_id=problem_id, access_token=access_token)
    except Exception as exc:
        logger.warning("Background mark_ai_problem_seen failed: %s", exc)


def _bg_record_user_solve(
    user_id: str,
    username: Optional[str],
    time_seconds: int,
    access_token: Optional[str],
    multiplier: float = 1.0,
    problem_id: Optional[int] = None,
    patch_grade: Optional[str] = None,
) -> None:
    try:
        record_user_solve(
            user_id=user_id,
            username=username,
            time_seconds=time_seconds,
            access_token=access_token,
            multiplier=multiplier,
            problem_id=problem_id,
            patch_grade=patch_grade,
        )
    except Exception as exc:
        logger.error("Background record_user_solve failed: %s", exc)


def _bg_reset_user_streak(
    user_id: str,
    username: Optional[str],
    access_token: Optional[str],
) -> None:
    try:
        reset_user_streak(
            user_id=user_id,
            username=username,
            access_token=access_token,
        )
    except Exception as exc:
        logger.error("Background reset_user_streak failed: %s", exc)


class UTF8JSONResponse(JSONResponse):
    """Default JSON response enforcing explicit UTF-8 charset."""
    media_type = "application/json; charset=utf-8"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initializes runtime SQLite DB & indexes at startup (never on bare module import)."""
    init_db()
    ensure_db_indexes()
    yield


app = FastAPI(
    title="LeeIQ API",
    version="1.6.2",
    default_response_class=UTF8JSONResponse,
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=500)

# Local dev / Render CORS configuration:
# - Production (default when APP_ENV / ENVIRONMENT is unset or "production"):
#   allows only https://leeiq.com and https://www.leeiq.com (plus explicit CORS_ORIGINS).
# - Local development (e.g. VS Code Live Server at http://127.0.0.1:5500):
#   set APP_ENV=development (or ENVIRONMENT=development) and optionally
#   CORS_ORIGINS=http://127.0.0.1:5500,http://localhost:5500
_PRODUCTION_CORS_ORIGINS = (
    "https://leeiq.com",
    "https://www.leeiq.com",
)
_DEV_CORS_ORIGINS = (
    "http://127.0.0.1:5500",
    "http://localhost:5500",
)


def _get_app_env() -> str:
    return (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()


def _is_local_dev_env() -> bool:
    env = _get_app_env()
    if env in ("development", "local"):
        return True
    if env == "production" or os.getenv("RENDER"):
        return False
    return True


def _build_allowed_origins() -> List[str]:
    """Builds the explicit CORS origin allowlist without wildcards."""
    is_dev = _is_local_dev_env()
    origins: List[str] = list(_PRODUCTION_CORS_ORIGINS)
    if is_dev:
        origins.extend(_DEV_CORS_ORIGINS)

    raw_extra = os.getenv("CORS_ORIGINS", "")
    for item in raw_extra.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned:
            continue
        if cleaned == "*" or "*" in cleaned:
            logger.warning("Ignoring unsafe wildcard entry in CORS_ORIGINS: %r", item)
            continue
        if cleaned not in origins:
            origins.append(cleaned)
    return origins


IS_PRODUCTION = not _is_local_dev_env()
ALLOWED_ORIGINS = _build_allowed_origins()
_DEV_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$" if not IS_PRODUCTION else None

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=_DEV_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
)


@app.exception_handler(SandboxUnavailableError)
async def sandbox_unavailable_handler(request: Request, exc: SandboxUnavailableError):
    """Returns a clean structured 503 JSON payload when the remote sandbox exhausts retries."""
    return UTF8JSONResponse(
        status_code=503,
        content={
            "error": exc.error,
            "message": exc.message,
            "retry_after": exc.retry_after,
        },
        headers={"Retry-After": str(exc.retry_after)},
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Never expose raw Python tracebacks, file paths, or secrets on unhandled exceptions."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return UTF8JSONResponse(
        status_code=500,
        content={"detail": "Internal server error."},
    )


@app.middleware("http")
async def ensure_utf8_charset(request: Request, call_next):
    """Ensures JSON, text, HTML, and SVG HTTP responses explicitly specify charset=utf-8."""
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    lower_ct = content_type.lower()
    if (
        content_type
        and "charset=" not in lower_ct
        and (
            lower_ct.startswith("text/")
            or lower_ct.startswith("application/json")
            or lower_ct.startswith("image/svg+xml")
        )
    ):
        response.headers["content-type"] = f"{content_type}; charset=utf-8"
    return response


@app.get("/")
def root():
    return {
        "status": "OK",
        "service": "LeeIQ Engine",
        "version": "1.6.2",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@app.api_route("/health", methods=["GET", "HEAD"])
def health_check(request: Request):
    """Lightweight unauthenticated health probe for Render and uptime monitors (<10ms, zero DB calls)."""
    if request.method == "HEAD":
        return Response(status_code=200)
    return {"status": "OK"}


@app.get("/categories")
@app.get("/api/categories")
def get_categories(mode: str = Query("practice", max_length=32)):
    norm_mode = normalize_mode(mode)
    now = time.monotonic()
    cached = _categories_cache.get(norm_mode)
    cached_ts = _categories_cache_ts.get(norm_mode, 0.0)
    if cached is None or (now - cached_ts) > _CATEGORIES_CACHE_TTL:
        cached = fetch_categories_summary(mode=norm_mode)
        _categories_cache[norm_mode] = cached
        _categories_cache_ts[norm_mode] = now
    return cached


@app.get("/daily-challenge")
def get_daily_challenge(
    mode: str = Query("practice", max_length=32),
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Returns today's deterministic Bug of the Day, IST midnight reset timestamps, and completion status."""
    norm_mode = normalize_mode(mode)
    date_ist, resets_at_utc, resets_at_ist = _get_daily_window_ist()
    if norm_mode == "real_world":
        return {
            "date_ist": date_ist,
            "date_utc": date_ist,
            "timezone": "IST (UTC+05:30)",
            "resets_at": resets_at_ist,
            "resets_at_utc": resets_at_utc,
            "xp_multiplier": 1,
            "problem": None,
            "completed_today": False,
        }
    date_ist_str, _, _ = _get_daily_window_ist()
    daily_problem = fetch_daily_catalog_problem(date_ist_str, mode=norm_mode)

    verified_user, access_token = _get_optional_verified_user(authorization)
    completed_today = (
        _has_solved_daily_today(
            user_id=verified_user["id"],
            daily_id=daily_problem["id"],
            ist_date_str=date_ist,
            access_token=access_token,
        )
        if (norm_mode == "practice" and verified_user and daily_problem)
        else False
    )

    return {
        "date_ist": date_ist,
        "date_utc": date_ist,  # Backwards-compatible alias carrying the authoritative IST rollover date
        "timezone": "IST (UTC+05:30)",
        "resets_at": resets_at_ist,
        "resets_at_utc": resets_at_utc,
        "xp_multiplier": 2,
        "problem": daily_problem,
        "completed_today": completed_today,
    }


@app.get("/get-problem")
def get_problem(
    request: Request,
    category: Optional[str] = Query(None, max_length=64, description="Filter by problem domain category"),
    difficulty: Optional[str] = Query(None, max_length=32, description="Filter by Easy, Medium, or Hard"),
    exclude_id: Optional[int] = Query(None, description="Exclude current problem ID to avoid immediate repeats"),
    mode: str = Query("practice", max_length=32, description="Catalog mode: practice, interview, or real_world"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    norm_mode = normalize_mode(mode)
    safe_cat, safe_diff = _validate_filters_or_400(category, difficulty)
    problem = fetch_random_problem(
        category=safe_cat,
        difficulty=safe_diff,
        exclude_id=exclude_id,
        mode=norm_mode,
    )
    if not problem:
        raise HTTPException(
            status_code=404,
            detail="No challenges were found matching the selected category and difficulty filter.",
        )
    verified_user, _ = _get_optional_verified_user(authorization)
    if norm_mode == "interview":
        active_session = (
            get_valid_active_interview_session(verified_user["id"], "interview", int(problem["id"]))
            if verified_user
            else None
        )
        if not active_session:
            return _build_locked_interview_payload(
                problem,
                language=problem.get("language") or "python",
                auth_required=not bool(verified_user),
            )
        payload = _sanitize_problem_for_client(problem)
        payload["locked"] = False
        payload["session"] = active_session
        payload["time_limit_seconds"] = active_session.get("time_limit_seconds")
        return payload

    actor_key = f"u:{verified_user['id']}" if verified_user else f"ip:{_get_client_ip(request)}"
    _record_solve_start(actor_key, problem["id"], mode=norm_mode)
    return _sanitize_problem_for_client(problem)


@app.get("/problems")
@app.get("/api/problems")
def list_problems_sequential(
    category: str = Query("All", max_length=64),
    difficulty: str = Query("All", max_length=32),
    sector: Optional[str] = Query(None, max_length=64),
    bug_category: Optional[str] = Query(None, max_length=64),
    mode: str = Query("practice", max_length=32),
    sort: Optional[str] = Query(None, max_length=32),
    user_id: Optional[str] = Query(None, max_length=128),  # Ignored in favor of verified JWT to prevent IDOR
    limit: int = Query(100, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    norm_mode = normalize_mode(mode)
    safe_cat, safe_diff = _validate_filters_or_400(category, difficulty)
    try:
        safe_sector = validate_sector_filter(sector)
        safe_bug_cat = validate_bug_category_filter(bug_category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    verified_user, access_token = _get_optional_verified_user(authorization)
    verified_uid = verified_user["id"] if verified_user else None

    solved_ids: Set[int] = set()
    if norm_mode in ("practice", "interview", "real_world") and verified_uid:
        try:
            solve_history = fetch_user_solve_history(
                verified_uid,
                access_token=access_token,
                limit=2000,
            )
            solved_ids = {
                int(r["problem_id"])
                for r in solve_history
                if r.get("problem_id") is not None and normalize_mode(r.get("mode")) == norm_mode
            }
        except Exception as exc:
            logger.warning("Solved IDs sync failed (%s): %s", type(exc).__name__, exc)
            solved_ids = set()

    catalog_page = list_catalog_problems_snapshot(
        mode=norm_mode,
        category=safe_cat,
        difficulty=safe_diff,
        sector=safe_sector,
        bug_category=safe_bug_cat,
        sort=sort,
        limit=limit,
        offset=offset,
    )

    problems_out = []
    for r in catalog_page["rows"]:
        item_out = {
            "id": r["id"],
            "title": r["title"],
            "difficulty": normalize_difficulty_label(r["difficulty"], default="Medium"),
            "category": r["category"] or "General",
            "language": r["language"] or "python",
            "tags": r["tags"][:4] if isinstance(r["tags"], list) else [],
            "test_count": r["test_count"],
            "description_preview": r["description_preview"],
            "solved": r["id"] in solved_ids,
        }
        if r.get("sector"):
            item_out["sector"] = r["sector"]
        if r.get("bug_category"):
            item_out["bug_category"] = r["bug_category"]
        problems_out.append(item_out)

    return {
        "total": catalog_page["total"],
        "problems": problems_out,
    }


def _load_problem_detail_context(
    norm_mode: str,
    problem_id: int,
    authorization: Optional[str],
    client_ip: str,
) -> Tuple[Dict[str, Any], Set[str], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Loads problem row from catalog cache, verifies optional JWT, and checks interview session."""
    row = fetch_catalog_problem_by_id(problem_id, mode=norm_mode)
    if not row:
        raise HTTPException(status_code=404, detail="Problem not found")

    verified_user, _ = _get_optional_verified_user(authorization)
    active_session: Optional[Dict[str, Any]] = None
    if norm_mode == "interview":
        if verified_user:
            active_session = get_valid_active_interview_session(
                verified_user["id"],
                "interview",
                int(row["id"]),
            )
    else:
        actor_key = f"u:{verified_user['id']}" if verified_user else f"ip:{client_ip}"
        _record_solve_start(actor_key, row["id"], mode=norm_mode)

    return row, set(row.keys()), verified_user, active_session


@app.get("/problems/{problem_id}")
@app.get("/api/problems/{problem_id}")
async def get_problem_by_id(
    problem_id: int,
    request: Request,
    mode: str = Query("practice", max_length=32),
    lang: str = Query("python", max_length=32),
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    try:
        canonical_lang, _ = _resolve_language_config(lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    norm_mode = normalize_mode(mode)
    row, row_keys, verified_user, active_session = await run_in_threadpool(
        _load_problem_detail_context,
        norm_mode,
        problem_id,
        authorization,
        _get_client_ip(request),
    )

    if norm_mode == "interview" and not active_session:
        return _build_locked_interview_payload(
            row,
            language=canonical_lang,
            auth_required=not bool(verified_user),
        )

    base_lang = row["language"] if ("language" in row_keys and row["language"]) else "python"
    parsed_tests = json.loads(row["test_cases"]) if isinstance(row["test_cases"], str) else (row["test_cases"] or [])
    raw_buggy_code = row["buggy_code"] or ""

    if canonical_lang != normalize_language_key(base_lang):
        try:
            active_code = await get_or_translate_problem_code_async(
                mode=norm_mode,
                problem_id=row["id"],
                language=canonical_lang,
                python_buggy_code=raw_buggy_code,
                title=row["title"] or "",
                description=row["description"] or "",
                test_cases=parsed_tests,
            )
        except Exception as exc:
            logger.warning(
                "Translation unavailable for problem %s (%s -> %s): %s",
                row["id"],
                norm_mode,
                canonical_lang,
                exc,
            )
            capture_service_exception(
                exc,
                service="gemini_translation",
                problem_id=row["id"],
                language=canonical_lang,
            )
            raise HTTPException(
                status_code=503,
                detail=f"Could not translate problem into {canonical_lang} right now. Please try again shortly.",
            )
    else:
        active_code = raw_buggy_code

    problem_payload = {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "difficulty": normalize_difficulty_label(row["difficulty"], default="Medium") if row["difficulty"] else "",
        "buggy_code": active_code,
        "test_cases": parsed_tests,
        "hint": row["hint"] if "hint" in row_keys else None,
        "category": row["category"],
        "tags": json.loads(row["tags"] or "[]") if isinstance(row["tags"], str) else (row["tags"] or []),
        "language": canonical_lang,
    }
    if "sector" in row_keys and row["sector"]:
        problem_payload["sector"] = row["sector"]
    if "bug_category" in row_keys and row["bug_category"]:
        problem_payload["bug_category"] = row["bug_category"]
    if "followup_question" in row_keys and row["followup_question"]:
        problem_payload["followup_question"] = row["followup_question"]
    if norm_mode == "interview" and active_session:
        problem_payload["locked"] = False
        problem_payload["session"] = active_session
        problem_payload["time_limit_seconds"] = active_session.get("time_limit_seconds")
    return _sanitize_problem_for_client(problem_payload)


@app.post("/generate-ai-problem")
def create_ai_problem(
    request: Request,
    background_tasks: BackgroundTasks,
    payload: Optional[GenerateAIProblemRequest] = Body(None),
    category: Optional[str] = Query(None, max_length=64),
    difficulty: Optional[str] = Query(None, max_length=32),
    language: Optional[str] = Query(None, max_length=32),
    user_id: Optional[str] = Query(None, max_length=128),  # Ignored in favor of verified JWT
    exclude_ids: Optional[str] = Query(None, max_length=2048),
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Shared Unseen AI Pool:
    1) Derives user identity strictly from verified Authorization JWT (never trusts query user_id).
    2) Signed-in users atomically claim an unseen problem via Supabase RPC get_next_unseen_ai_problem
       (falling back to fetch_unseen_ai_problem if the RPC isn't deployed yet), only calling the LLM on miss.
    3) Guests receive stored pool problems excluding exclude_ids (0 LLM calls), getting 401 when exhausted.
    """
    global _categories_cache

    client_ip = _get_client_ip(request)
    _check_bucket_rate_limit(
        lock=_AI_RATE_LOCK,
        buckets=_AI_RATE_BUCKETS,
        client_ip=client_ip,
        min_interval=_AI_MIN_INTERVAL_SEC,
        max_per_min=_AI_MAX_PER_MIN,
        wait_msg="Please wait a few seconds before generating another AI bug.",
        cap_msg="AI bug generation rate limit reached. Try again in a minute.",
    )

    eff_category = category if category is not None else (payload.category if payload else None)
    eff_difficulty = difficulty if difficulty is not None else (payload.difficulty if payload else None)
    eff_language = language if language is not None else (payload.language if payload else None)

    safe_cat, safe_diff = _validate_filters_or_400(
        normalize_ai_wildcard(eff_category),
        normalize_ai_wildcard(eff_difficulty),
    )
    safe_lang: Optional[str] = None
    norm_eff_lang = normalize_ai_language(eff_language)
    if norm_eff_lang:
        try:
            safe_lang, _ = _resolve_language_config(norm_eff_lang)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    parsed_excludes = _parse_exclude_ids(exclude_ids)
    if payload and payload.exclude_ids:
        for eid in payload.exclude_ids:
            if isinstance(eid, int) and eid > 0:
                parsed_excludes.add(eid)

    verified_user, access_token = _get_optional_verified_user(authorization)
    verified_uid = verified_user["id"] if verified_user else None
    actor_key = f"u:{verified_uid}" if verified_uid else f"ip:{client_ip}"

    # ── Path A: Authenticated user (atomic RPC claim -> fallback -> LLM on miss) ──
    if verified_uid:
        claimed_prob, rpc_ok = claim_next_unseen_ai_problem_rpc(
            user_id=verified_uid,
            category=safe_cat,
            difficulty=safe_diff,
            language=safe_lang,
        )
        if claimed_prob:
            if safe_cat:
                claimed_prob["category"] = safe_cat
            _cache_ai_problem(claimed_prob)
            _record_solve_start(actor_key, claimed_prob["id"])
            return {
                **_sanitize_problem_for_client(claimed_prob),
                "source": "ai_pool",
                "pool_source": "pool",
                "is_ai_problem": True,
                "unranked": True,
            }

        if not rpc_ok:
            pooled_problem, unseen_remaining = fetch_unseen_ai_problem(
                user_id=verified_uid,
                category=safe_cat,
                difficulty=safe_diff,
                exclude_ids=parsed_excludes,
                access_token=access_token,
            )
            if pooled_problem:
                if safe_cat:
                    pooled_problem["category"] = safe_cat
                _cache_ai_problem(pooled_problem)
                _record_solve_start(actor_key, pooled_problem["id"])
                background_tasks.add_task(_bg_mark_seen, verified_uid, int(pooled_problem["id"]), access_token)
                if unseen_remaining < _AI_POOL_MIN_BUFFER:
                    background_tasks.add_task(_bg_refill_ai_pool, safe_cat, safe_diff or "Medium")
                return {
                    **_sanitize_problem_for_client(pooled_problem),
                    "source": "ai_pool",
                    "pool_source": "pool",
                    "is_ai_problem": True,
                    "unranked": True,
                }
    else:
        # ── Path B: Guest (stored pool only; NEVER trigger paid LLM synthesis) ──
        guest_prob = fetch_guest_pool_ai_problem(
            exclude_ids=parsed_excludes,
            category=safe_cat,
            difficulty=safe_diff,
            language=safe_lang,
        )
        if guest_prob:
            if safe_cat:
                guest_prob["category"] = safe_cat
            _cache_ai_problem(guest_prob)
            _record_solve_start(actor_key, guest_prob["id"])
            return {
                **_sanitize_problem_for_client(guest_prob),
                "source": "ai_pool",
                "pool_source": "pool",
                "is_ai_problem": True,
                "unranked": True,
            }
        raise HTTPException(
            status_code=401,
            detail="You've solved all cached AI bugs for this filter! Sign in required to generate a fresh AI challenge.",
        )

    # ── Path C: Authenticated user exhausted pool -> Fresh LLM generation ──
    _check_bucket_rate_limit(
        lock=_AI_LIVE_USER_MIN_LOCK,
        buckets=_AI_LIVE_USER_MIN_BUCKETS,
        client_ip=f"u:{verified_uid}",
        min_interval=0.0,
        max_per_min=_AI_LIVE_USER_MAX_PER_MIN,
        wait_msg="Please wait a moment before generating another fresh AI bug.",
        cap_msg="Fresh AI generation rate limit reached (5/min). Try again in a minute.",
    )
    quota_key, quota_global_ts = _check_live_ai_quota(client_ip=client_ip, verified_uid=verified_uid)

    try:
        target_diff = safe_diff or "Medium"
        problem = generate_ai_bug_challenge(category=safe_cat, difficulty=target_diff)
        if safe_cat:
            problem["category"] = safe_cat
        if safe_lang and not problem.get("language"):
            problem["language"] = safe_lang
        problem["language"] = normalize_ai_language(problem.get("language"), default="python") or "python"
        problem = save_ai_problem_to_pool(problem, creator_user_id=verified_uid)
        _categories_cache.clear()
        _categories_cache_ts.clear()
        _cache_ai_problem(problem)
        if "id" in problem:
            _record_solve_start(actor_key, problem["id"])
        background_tasks.add_task(_bg_refill_ai_pool, safe_cat, target_diff)
        return {
            **_sanitize_problem_for_client(problem),
            "source": "live_ai",
            "pool_source": "llm",
            "is_ai_problem": True,
            "unranked": True,
        }
    except GeminiQuotaExhaustedError as exc:
        _rollback_live_ai_quota(quota_key, quota_global_ts)
        logger.warning("Gemini 429 during live AI generation; checking seeded AI pool fallback: %s", exc)
        fallback_prob, _ = fetch_unseen_ai_problem(
            user_id=verified_uid,
            exclude_ids=parsed_excludes,
            access_token=access_token,
        )
        if fallback_prob:
            _cache_ai_problem(fallback_prob)
            _record_solve_start(actor_key, fallback_prob["id"])
            background_tasks.add_task(_bg_mark_seen, verified_uid, int(fallback_prob["id"]), access_token)
            return {
                **_sanitize_problem_for_client(fallback_prob),
                "source": "ai_pool_fallback",
                "pool_source": "pool",
                "is_ai_problem": True,
                "unranked": True,
            }
        raise HTTPException(
            status_code=429,
            detail="AI generator is temporarily busy on Gemini Free Tier. Please retry in a moment or solve from the main catalog.",
        )
    except Exception as exc:
        _rollback_live_ai_quota(quota_key, quota_global_ts)
        logger.exception("Live AI challenge generation failed")
        capture_service_exception(exc, service="gemini_problem_gen")
        if "429" in str(exc) or "resource_exhausted" in str(exc).lower():
            raise HTTPException(
                status_code=429,
                detail="AI generator is temporarily busy on Gemini Free Tier. Please retry in a moment or solve from the main catalog.",
            )
        raise HTTPException(
            status_code=503,
            detail="Could not generate AI challenge right now. Please try again shortly.",
        )


def _resolve_problem_starter_and_cache(
    problem_id: int,
    mode: str,
    canonical_lang: str,
) -> Tuple[Optional[str], Optional[List[Dict[str, Any]]], Optional[str]]:
    """Loads starter code, test cases, and cached non-Python translation off the event loop."""
    cached = _get_cached_ai_problem(problem_id) if problem_id >= 100000 else None
    if cached is None and problem_id >= 100000:
        durable = fetch_ai_problem_by_id(problem_id)
        if durable:
            _cache_ai_problem(durable)
            cached = durable
    starter = cached.get("buggy_code") if cached else None
    eval_tests = cached.get("test_cases") if cached else None
    if not eval_tests or starter is None:
        db_tests, db_starter = fetch_problem_eval_data(problem_id, mode=mode)
        if not eval_tests:
            eval_tests = db_tests
        if starter is None:
            starter = db_starter
    translated_cached: Optional[str] = None
    if canonical_lang != "python":
        translated_cached = get_cached_translation(mode, problem_id, canonical_lang)
    return starter, eval_tests, translated_cached


@app.post("/run-code")
@app.post("/run")
@app.post("/api/run")
async def run_code(payload: RunCodeRequest, request: Request):
    """
    Safe Test Run sandbox: executes user code with custom stdin inside the multi-runtime sandbox.
    Never modifies streaks or writes to Supabase.
    """
    _check_bucket_rate_limit(
        lock=_RUN_RATE_LOCK,
        buckets=_RUN_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_RUN_MIN_INTERVAL_SEC,
        max_per_min=_RUN_MAX_PER_MIN,
        wait_msg="Please wait a moment before running another test.",
        cap_msg="Test Run rate limit reached (25/min). Wait a few seconds and try again.",
    )
    try:
        run_lang = payload.language or "python"
        canonical_lang = normalize_language_key(run_lang)
        run_res = await run_in_threadpool(
            run_custom_code,
            user_code=payload.user_code,
            stdin_data=payload.stdin or "",
            language=run_lang,
        )
        if payload.problem_id and isinstance(run_res, dict):
            try:
                run_mode = normalize_mode(getattr(payload, "mode", None))
                starter, eval_tests, translated_starter = await run_in_threadpool(
                    _resolve_problem_starter_and_cache,
                    payload.problem_id,
                    run_mode,
                    canonical_lang,
                )
                if canonical_lang != "python":
                    if not translated_starter and isinstance(starter, str) and starter.strip():
                        translated_starter = await get_or_translate_problem_code_async(
                            mode=run_mode,
                            problem_id=payload.problem_id,
                            language=canonical_lang,
                            python_buggy_code=starter,
                            test_cases=eval_tests,
                        )
                    starter = translated_starter
                if isinstance(starter, str) and starter.strip():
                    starter = strip_language_comments(starter, canonical_lang)
                    patch_check = validate_minimal_patch(starter, payload.user_code, language=canonical_lang)
                    if not patch_check["valid"]:
                        run_res["patch_warning"] = patch_check["message"]
            except Exception as exc:
                logger.warning("Run patch warning lookup failed (%s): %s", type(exc).__name__, exc)
        return run_res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/sessions/start")
def start_timed_session(
    payload: StartSessionRequest,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Creates or resumes the user's authoritative server-clock timed session for
    (user_id, mode, problem_id). Refreshing the page returns the existing unexpired session.
    """
    verified_user, _ = _require_verified_user(authorization)
    norm_mode = normalize_mode(payload.mode)

    db_tests, _ = fetch_problem_eval_data(payload.problem_id, mode=norm_mode)
    if not db_tests:
        raise HTTPException(status_code=404, detail="Problem not found.")

    return start_or_get_interview_session(
        user_id=verified_user["id"],
        mode=norm_mode,
        problem_id=payload.problem_id,
    )


def _prepare_submit_context(
    authorization: Optional[str],
    problem_id: int,
    submit_mode: str,
    canonical_lang: str,
) -> Tuple[str, str, str, Any, Optional[str], Optional[str]]:
    """Verifies JWT and resolves problem tests/starter/cached translation in a worker thread."""
    verified_user, verified_token = _require_verified_user(authorization)
    verified_uid = verified_user["id"]
    verified_name = verified_user.get("username") or "Engineer"

    starter_code, test_cases, translated_starter = _resolve_problem_starter_and_cache(
        problem_id=problem_id,
        mode=submit_mode,
        canonical_lang=canonical_lang,
    )
    if not test_cases:
        raise HTTPException(status_code=404, detail="Problem test cases not found on server.")

    return verified_uid, verified_name, verified_token, test_cases, starter_code, translated_starter


def _safe_record_submission_log(**kwargs: Any) -> None:
    """Persists submission audit telemetry without breaking client responses on failure."""
    try:
        record_submission_log(**kwargs)
    except Exception as exc:
        logger.warning("record_submission_log failed (%s): %s", type(exc).__name__, exc)


def _pre_eval_submit_gates(
    verified_uid: str,
    submit_mode: str,
    problem_id: int,
    canonical_lang: str,
    user_code: str,
    starter_code: Optional[str],
    session_id: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[datetime]]:
    """Runs minimal-patch validation and interview session timing gates off the event loop."""
    if isinstance(starter_code, str):
        starter_code = strip_language_comments(starter_code, canonical_lang)

    if isinstance(starter_code, str) and starter_code.strip():
        patch_validation = validate_minimal_patch(
            original_code=starter_code,
            submitted_code=user_code,
            language=canonical_lang,
        )
        if not patch_validation["valid"]:
            _safe_record_submission_log(
                user_id=verified_uid,
                mode=submit_mode,
                problem_id=problem_id,
                language=canonical_lang,
                status="rejected",
                elapsed_seconds=0,
                xp_awarded=0,
                session_id=session_id,
            )
            return (
                {
                    "passed": False,
                    "rejected_reason": patch_validation["reason"],
                    "message": patch_validation["message"],
                    "patch_validation": patch_validation,
                },
                None,
                None,
            )

    if submit_mode != "interview":
        return None, None, None

    active_interview_session = get_interview_session_for_submit(
        user_id=verified_uid,
        mode="interview",
        problem_id=problem_id,
        session_id=session_id,
    )
    now_utc = datetime.now(timezone.utc)
    start_dt = _parse_utc_dt(active_interview_session.get("started_at")) if active_interview_session else None
    exp_dt = _parse_utc_dt(active_interview_session.get("expires_at")) if active_interview_session else None
    sess_status = (active_interview_session or {}).get("status")

    if not active_interview_session or sess_status != "active" or not start_dt or not exp_dt:
        elapsed = max(0, int((now_utc - start_dt).total_seconds())) if start_dt else 0
        _safe_record_submission_log(
            user_id=verified_uid,
            mode="interview",
            problem_id=problem_id,
            language=canonical_lang,
            status="timed_out",
            elapsed_seconds=elapsed,
            xp_awarded=0,
            session_id=active_interview_session.get("id") if active_interview_session else session_id,
        )
        return (
            {
                "passed": False,
                "status": "timed_out",
                "rejected_reason": "timed_out",
                "elapsed_seconds": elapsed,
                "xp_awarded": 0,
                "message": "Time Expired: no active timed interview session found for this challenge.",
            },
            None,
            None,
        )

    if now_utc > exp_dt + timedelta(seconds=INTERVIEW_GRACE_SECONDS):
        elapsed = max(0, int((now_utc - start_dt).total_seconds()))
        finalize_interview_session(
            active_interview_session["id"],
            "expired",
            elapsed,
            submitted_at=now_utc,
        )
        _safe_record_submission_log(
            user_id=verified_uid,
            mode="interview",
            problem_id=problem_id,
            language=canonical_lang,
            status="timed_out",
            elapsed_seconds=elapsed,
            xp_awarded=0,
            session_id=active_interview_session["id"],
        )
        return (
            {
                "passed": False,
                "status": "timed_out",
                "rejected_reason": "timed_out",
                "elapsed_seconds": elapsed,
                "xp_awarded": 0,
                "message": f"Time Expired: submitted after your {int((exp_dt - start_dt).total_seconds())}s server window (+{INTERVIEW_GRACE_SECONDS}s grace).",
            },
            None,
            None,
        )

    return None, active_interview_session, start_dt


def _finalize_submit_result(
    result: Dict[str, Any],
    verified_uid: str,
    verified_name: str,
    verified_token: str,
    client_ip: str,
    submit_mode: str,
    problem_id: int,
    canonical_lang: str,
    active_interview_session: Optional[Dict[str, Any]],
    session_start_dt: Optional[datetime],
    client_active_seconds: Optional[int] = None,
    raw_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Persists solve, streak, daily bonus, and submission telemetry off the event loop."""
    is_ai_problem = is_unranked_ai_entry(raw_mode, problem_id)
    effective_log_mode = "ai" if is_ai_problem else submit_mode

    if submit_mode == "interview" and session_start_dt is not None:
        authoritative_elapsed = max(0, int((datetime.now(timezone.utc) - session_start_dt).total_seconds()))
        bonus_elapsed = authoritative_elapsed
    else:
        authoritative_elapsed, bonus_elapsed = _consume_solve_elapsed_seconds(
            primary_key=f"u:{verified_uid}",
            problem_id=problem_id,
            fallback_key=f"ip:{client_ip}",
            mode=submit_mode,
            client_active_seconds=client_active_seconds,
            consume=bool(result.get("passed")),
        )

    patch_metrics = result.get("patch_metrics") or {}

    if result["passed"]:
        if is_ai_problem:
            # Unranked AI Mode: 0 XP, ZERO leaderboard score/solves pollution, updates streak + heatmap + Recent Submissions
            try:
                updated_profile = record_unranked_ai_solve(
                    user_id=verified_uid,
                    username=verified_name,
                    access_token=verified_token,
                )
                if updated_profile:
                    result["profile"] = updated_profile
            except Exception as exc:
                logger.error("record_unranked_ai_solve failed: %s", exc)

            result["status"] = "passed"
            result["elapsed_seconds"] = authoritative_elapsed
            result["xp_awarded"] = 0
            result["points_awarded"] = 0
            result["daily_bonus"] = False
            result["xp_multiplier"] = 1
            result["is_ai_problem"] = True
            result["unranked"] = True
            result["already_solved"] = False

            _safe_record_submission_log(
                user_id=verified_uid,
                mode="ai",
                problem_id=problem_id,
                language=canonical_lang,
                status="passed",
                elapsed_seconds=authoritative_elapsed,
                xp_awarded=0,
                patch_grade=patch_metrics.get("grade"),
                session_id=None,
            )
            return result

        with acquire_user_submit_lock(verified_uid):
            if submit_mode == "interview" and active_interview_session:
                finalize_interview_session(
                    active_interview_session["id"],
                    "completed",
                    authoritative_elapsed,
                    submitted_at=datetime.now(timezone.utc),
                )

            date_ist_str, _, _ = _get_daily_window_ist()
            daily_prob: Optional[Dict[str, Any]] = None
            if submit_mode == "practice":
                try:
                    daily_prob = fetch_daily_catalog_problem(date_ist_str, mode="practice")
                except Exception:
                    daily_prob = None

            is_daily_target = bool(daily_prob and int(problem_id) == int(daily_prob["id"]))
            already_claimed_daily = (
                _has_solved_daily_today(
                    user_id=verified_uid,
                    daily_id=problem_id,
                    ist_date_str=date_ist_str,
                    access_token=verified_token,
                )
                if is_daily_target
                else False
            )
            apply_daily_bonus = is_daily_target and not already_claimed_daily

            awarded_xp = 0
            try:
                updated_profile = record_user_solve(
                    user_id=verified_uid,
                    username=verified_name,
                    time_seconds=bonus_elapsed,
                    access_token=verified_token,
                    multiplier=float(patch_metrics.get("multiplier", 1.0)),
                    problem_id=problem_id,
                    patch_grade=patch_metrics.get("grade"),
                    daily_multiplier=2 if apply_daily_bonus else 1,
                    mode=submit_mode,
                )
                if updated_profile:
                    result["profile"] = updated_profile
                    awarded_xp = int(updated_profile.get("points_earned") or 0)
                    if apply_daily_bonus and awarded_xp > 0:
                        result["daily_bonus"] = True
                        result["xp_multiplier"] = 2
                    else:
                        result["daily_bonus"] = False
                        result["xp_multiplier"] = 1
            except Exception as exc:
                logger.error("record_user_solve failed: %s", exc)

        result["status"] = "passed"
        result["elapsed_seconds"] = authoritative_elapsed
        result["xp_awarded"] = awarded_xp
        result["points_awarded"] = awarded_xp
        result["already_solved"] = bool((result.get("profile") or {}).get("already_solved", False))

        if submit_mode == "real_world":
            rw_details = fetch_real_world_post_solve_details(problem_id)
            if rw_details:
                if rw_details.get("root_cause"):
                    result["root_cause"] = rw_details["root_cause"]
                if rw_details.get("followup_question"):
                    result["followup_question"] = rw_details["followup_question"]
                if rw_details.get("sector"):
                    result["sector"] = rw_details["sector"]
                if rw_details.get("bug_category"):
                    result["bug_category"] = rw_details["bug_category"]

        _safe_record_submission_log(
            user_id=verified_uid,
            mode=effective_log_mode,
            problem_id=problem_id,
            language=canonical_lang,
            status="passed",
            elapsed_seconds=authoritative_elapsed,
            xp_awarded=awarded_xp,
            patch_grade=patch_metrics.get("grade"),
            session_id=active_interview_session["id"] if active_interview_session else None,
        )
    else:
        result["status"] = "failed"
        result["elapsed_seconds"] = authoritative_elapsed
        result["xp_awarded"] = 0
        if is_ai_problem:
            result["is_ai_problem"] = True
            result["unranked"] = True
            result["points_awarded"] = 0
        _safe_record_submission_log(
            user_id=verified_uid,
            mode=effective_log_mode,
            problem_id=problem_id,
            language=canonical_lang,
            status="failed",
            elapsed_seconds=authoritative_elapsed,
            xp_awarded=0,
            session_id=active_interview_session["id"] if active_interview_session else None,
        )

    return result


@app.post("/submit-patch")
@app.post("/submit")
@app.post("/api/submit")
async def submit_patch(
    payload: SubmitPatchRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Hardened patch judge:
    - Rate-limited per IP (2.0s min interval, 15/min cap).
    - Never trusts client-supplied user_id, test_cases, elapsed_seconds, time_taken, or passed flags.
    - Enforces server-side timed sessions for Interview mode and idempotent XP per (user_id, mode, problem_id).
    """
    client_ip = _get_client_ip(request)
    _check_bucket_rate_limit(
        lock=_SUBMIT_RATE_LOCK,
        buckets=_SUBMIT_RATE_BUCKETS,
        client_ip=client_ip,
        min_interval=_SUBMIT_MIN_INTERVAL_SEC,
        max_per_min=_SUBMIT_MAX_PER_MIN,
        wait_msg="Please wait a couple seconds before submitting another patch.",
        cap_msg="Submission rate limit reached (15/min). Wait a moment and try again.",
    )

    if not payload.problem_id:
        raise HTTPException(status_code=400, detail="Missing problem_id.")

    submit_mode = normalize_mode(getattr(payload, "mode", None))
    submit_lang = getattr(payload, "language", "python") or "python"
    try:
        canonical_lang, _ = _resolve_language_config(submit_lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    (
        verified_uid,
        verified_name,
        verified_token,
        test_cases,
        starter_code,
        translated_starter,
    ) = await run_in_threadpool(
        _prepare_submit_context,
        authorization,
        payload.problem_id,
        submit_mode,
        canonical_lang,
    )

    if canonical_lang != "python":
        if not translated_starter and isinstance(starter_code, str) and starter_code.strip():
            try:
                translated_starter = await get_or_translate_problem_code_async(
                    mode=submit_mode,
                    problem_id=payload.problem_id,
                    language=canonical_lang,
                    python_buggy_code=starter_code,
                    test_cases=test_cases,
                )
            except Exception as exc:
                logger.warning(
                    "Could not resolve translated starter for problem %s (%s): %s",
                    payload.problem_id,
                    canonical_lang,
                    exc,
                )
                capture_service_exception(
                    exc,
                    service="gemini_translation",
                    problem_id=payload.problem_id,
                    language=canonical_lang,
                )
                raise HTTPException(
                    status_code=503,
                    detail=f"Could not prepare {canonical_lang} baseline for grading right now. Please retry shortly.",
                )
        starter_code = translated_starter or starter_code

    early_response, active_interview_session, session_start_dt = await run_in_threadpool(
        _pre_eval_submit_gates,
        verified_uid,
        submit_mode,
        payload.problem_id,
        canonical_lang,
        payload.user_code,
        starter_code,
        getattr(payload, "session_id", None),
    )
    if early_response is not None:
        return early_response

    cleaned_starter = strip_language_comments(starter_code, canonical_lang) if isinstance(starter_code, str) else starter_code

    try:
        result = await run_in_threadpool(
            evaluate_patch,
            user_code=payload.user_code,
            test_cases=test_cases,
            language=canonical_lang,
            starter_code=cleaned_starter,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return await run_in_threadpool(
        _finalize_submit_result,
        result,
        verified_uid,
        verified_name,
        verified_token,
        client_ip,
        submit_mode,
        payload.problem_id,
        canonical_lang,
        active_interview_session,
        session_start_dt,
        getattr(payload, "active_seconds", None),
        getattr(payload, "mode", None),
    )


@app.post("/get-hint")
def get_hint(
    payload: HintRequest,
    request: Request,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    _check_bucket_rate_limit(
        lock=_HINT_RATE_LOCK,
        buckets=_HINT_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_HINT_MIN_INTERVAL_SEC,
        max_per_min=_HINT_MAX_PER_MIN,
        wait_msg="Please wait a moment before requesting another hint.",
        cap_msg="Hint rate limit reached (20/min). Try again in a minute.",
    )
    if payload.problem_id:
        hint_mode = normalize_mode(getattr(payload, "mode", None))
        if hint_mode == "interview":
            verified_user, _ = _get_optional_verified_user(authorization)
            if not verified_user or not get_valid_active_interview_session(
                verified_user["id"],
                "interview",
                int(payload.problem_id),
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Start your timed interview session before viewing hints.",
                )
        cached_prob = _get_cached_ai_problem(payload.problem_id) if payload.problem_id >= 100000 else None
        if cached_prob and cached_prob.get("hint"):
            return {"hint": cached_prob["hint"]}

        if payload.problem_id >= 100000:
            durable_prob = fetch_ai_problem_by_id(payload.problem_id)
            if durable_prob:
                _cache_ai_problem(durable_prob)
                if durable_prob.get("hint"):
                    return {"hint": durable_prob["hint"]}

        hint = fetch_problem_hint(payload.problem_id, mode=hint_mode)
        if hint:
            return {"hint": hint}

    return {"hint": "Examine variable boundaries, data types, and how loops handle edge conditions."}


@app.post("/review-patch")
def review_patch(
    payload: ReviewPatchRequest,
    request: Request,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Rate-limited, authenticated Senior Engineer code review comparing buggy_code against the user's passing patch."""
    verified_user, _ = _require_verified_user(
        authorization,
        missing_detail="Sign in required to use AI patch review.",
    )
    user_rate_key = f"u:{verified_user['id']}"
    _check_bucket_rate_limit(
        lock=_REVIEW_RATE_LOCK,
        buckets=_REVIEW_RATE_BUCKETS,
        client_ip=user_rate_key,
        min_interval=_REVIEW_MIN_INTERVAL_SEC,
        max_per_min=_REVIEW_MAX_PER_MIN,
        wait_msg="Please wait a moment before requesting another code review.",
        cap_msg="Review rate limit reached (15/min). Try again in a minute.",
    )
    _check_bucket_rate_limit(
        lock=_REVIEW_RATE_LOCK,
        buckets=_REVIEW_RATE_BUCKETS,
        client_ip=f"ip:{_get_client_ip(request)}",
        min_interval=_REVIEW_MIN_INTERVAL_SEC,
        max_per_min=_REVIEW_MAX_PER_MIN,
        wait_msg="Please wait a moment before requesting another code review.",
        cap_msg="Review rate limit reached (15/min). Try again in a minute.",
    )

    rev_mode = normalize_mode(getattr(payload, "mode", None))
    problem_meta: Optional[Dict[str, Any]] = None
    row = fetch_catalog_problem_by_id(payload.problem_id, mode=rev_mode)
    if row:
        problem_meta = {
            "title": row["title"],
            "difficulty": row["difficulty"] or "Medium",
            "category": row["category"] or "General",
            "description": row["description"] or "",
            "buggy_code": row["buggy_code"] or "",
        }

    if not problem_meta:
        cached_prob = _get_cached_ai_problem(payload.problem_id)
        if cached_prob:
            problem_meta = {
                "title": cached_prob.get("title") or f"Challenge #{payload.problem_id}",
                "difficulty": cached_prob.get("difficulty") or "Medium",
                "category": cached_prob.get("category") or "General",
                "description": cached_prob.get("description") or "",
                "buggy_code": cached_prob.get("buggy_code") or "",
            }

    if not problem_meta:
        raise HTTPException(status_code=404, detail="Problem not found.")

    rev_lang = payload.language or "python"
    clean_buggy = strip_language_comments(problem_meta["buggy_code"], rev_lang)
    return review_user_patch(
        title=problem_meta["title"],
        difficulty=problem_meta["difficulty"],
        category=problem_meta["category"],
        description=problem_meta["description"],
        buggy_code=clean_buggy,
        user_code=payload.user_code,
        language=rev_lang,
    )


@app.get("/profile/{user_id}")
def get_user_profile(
    user_id: str,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Enforces strict JWT verification + owner match (Fixes Bug #2 IDOR)."""
    verified_user, token = _require_verified_user(authorization)
    if verified_user["id"] != user_id:
        raise HTTPException(status_code=403, detail="Forbidden: cannot access another user's profile.")

    profile = fetch_user_profile(user_id=verified_user["id"], access_token=token)
    if not profile:
        profile = ensure_user_profile(
            user_id=verified_user["id"],
            username=verified_user.get("username"),
        )

    solve_rows = fetch_user_solve_history(user_id=verified_user["id"], access_token=token)
    score_val, total_solved = reconcile_user_xp_and_solves(
        user_id=verified_user["id"],
        profile=profile,
        solve_rows=solve_rows,
        persist_if_drifted=True,
    )
    activity = compute_activity_summary(solve_rows)
    effective_streak, unified_max_streak, resolved_last_streak_date = compute_unified_streak(
        profile,
        solve_rows,
    )

    solved_ids_by_mode: Dict[str, List[int]] = {m: [] for m in VALID_MODES}
    seen_solved_pairs: Set[Tuple[str, int]] = set()
    for sr in solve_rows:
        pid_raw = sr.get("problem_id")
        if pid_raw is None:
            continue
        sm = normalize_mode(sr.get("mode"))
        spid = int(pid_raw)
        if (sm, spid) not in seen_solved_pairs:
            seen_solved_pairs.add((sm, spid))
            solved_ids_by_mode.setdefault(sm, []).append(spid)

    return {
        **profile,
        **activity,
        "score": score_val,
        "total_xp": score_val,
        "solves": total_solved,
        "total_solved": total_solved,
        "streak": effective_streak,
        "current_streak": effective_streak,
        "max_streak": unified_max_streak,
        "last_streak_date": resolved_last_streak_date,
        "solved_ids_by_mode": solved_ids_by_mode,
        "recent_solves": solve_rows[:20],
    }


@app.get("/leaderboard")
def get_leaderboard(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    mode: Optional[str] = Query(None, max_length=32),
):
    payload, cache_status = fetch_leaderboard_page_with_cache_status(limit=limit, offset=offset, mode=mode)
    response.headers["X-Cache"] = cache_status
    return payload.get("leaderboard", [])


@app.get("/api/leaderboard")
def get_api_leaderboard(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    mode: Optional[str] = Query(None, max_length=32),
):
    """Live paginated global leaderboard sourced from Supabase / server runtime DB (zero PII)."""
    payload, cache_status = fetch_leaderboard_page_with_cache_status(limit=limit, offset=offset, mode=mode)
    response.headers["X-Cache"] = cache_status
    return payload


@app.get("/api/profile/me")
def get_my_profile(authorization: Optional[str] = Header(None, alias="Authorization")):
    """Authenticated live user dashboard bundle: rank, mode breakdown, difficulty stats & submissions."""
    verified_user, token = _require_verified_user(authorization)
    return fetch_profile_me_bundle(
        user_id=verified_user["id"],
        username=verified_user.get("username"),
        access_token=token,
    )


@app.put("/api/profile/me")
@app.patch("/api/profile/me")
def update_my_profile(
    payload: ProfileUpdateRequest,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Updates editable profile fields while strictly locking the provider-verified email address."""
    verified_user, _ = _require_verified_user(authorization)
    if payload.email is not None:
        submitted_email = payload.email.strip().lower()
        verified_email = str(verified_user.get("email") or "").strip().lower()
        if submitted_email and submitted_email != verified_email:
            raise HTTPException(
                status_code=400,
                detail="Email address is verified by your sign-in provider and cannot be modified.",
            )
    try:
        updated = update_user_profile_settings(
            user_id=verified_user["id"],
            verified_email=verified_user.get("email") or "",
            raw_payload=payload.model_dump(exclude_unset=True),
        )
    except UsernameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "saved", "profile": updated}


@app.get("/api/profile/{username}")
def get_public_profile_by_handle(username: str, request: Request):
    """Read-only public profile lookup by username (zero PII / email)."""
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    dossier = fetch_public_profile_dossier(username)
    if not dossier:
        profile = fetch_public_profile_by_username(username)
        if not profile:
            raise HTTPException(status_code=404, detail="Developer profile not found")
        for forbidden in ("id", "user_id", "email"):
            profile.pop(forbidden, None)
        return profile

    forbidden_keys = (
        "email",
        "password",
        "access_token",
        "token",
        "settings",
        "user_code",
        "buggy_code",
        "submitted_code",
        "patch",
    )
    prof = dossier.get("profile")
    if isinstance(prof, dict):
        for k in forbidden_keys + ("id", "user_id"):
            prof.pop(k, None)
    for k in forbidden_keys:
        dossier.pop(k, None)
    return dossier


@app.get("/public-profile/{username}")
def get_public_profile(username: str, request: Request):
    """Unauthenticated, read-only public profile endpoint (zero PII leaked)."""
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    profile = fetch_public_profile_by_username(username)
    if not profile:
        raise HTTPException(status_code=404, detail="Developer profile not found")

    # Defense-in-depth: strip any private keys before serializing
    for forbidden in ("id", "user_id", "email"):
        profile.pop(forbidden, None)
    return profile


@app.get("/api/users/{user_id}/public-profile")
def get_public_engineer_dossier(user_id: str, request: Request):
    """
    Bundled read-only Codeforces-style public engineer dossier (stats, difficulty/category
    breakdown, 12-week heatmap activity, and solved challenge metadata without code patches).
    """
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    dossier = fetch_public_profile_dossier(user_id)
    if not dossier:
        raise HTTPException(status_code=404, detail="Engineer profile not found")

    forbidden_keys = (
        "email",
        "password",
        "access_token",
        "token",
        "settings",
        "user_code",
        "buggy_code",
        "submitted_code",
        "patch",
    )
    prof = dossier.get("profile")
    if isinstance(prof, dict):
        for k in forbidden_keys + ("id", "user_id"):
            prof.pop(k, None)
    for k in forbidden_keys:
        dossier.pop(k, None)
    return dossier


def _badge_tier_palette(solves_cnt: int, found: bool = True) -> Dict[str, str]:
    if not found:
        return {
            "c1": "#64748b",
            "c2": "#334155",
            "c3": "#1e293b",
            "accent": "#94a3b8",
            "sparkle": "#64748b",
            "metal_name": "Unranked",
        }
    if solves_cnt >= 50:
        return {
            "c1": "#6ee7b7",
            "c2": "#10b981",
            "c3": "#047857",
            "accent": "#34d399",
            "sparkle": "#a7f3d0",
            "metal_name": "Emerald Diamond",
        }
    if solves_cnt >= 25:
        return {
            "c1": "#fef08a",
            "c2": "#eab308",
            "c3": "#a16207",
            "accent": "#facc15",
            "sparkle": "#fef9c3",
            "metal_name": "Gold",
        }
    if solves_cnt >= 10:
        return {
            "c1": "#e2e8f0",
            "c2": "#94a3b8",
            "c3": "#475569",
            "accent": "#e2e8f0",
            "sparkle": "#f8fafc",
            "metal_name": "Silver",
        }
    return {
        "c1": "#cd7f32",
        "c2": "#f4b183",
        "c3": "#8c4a1c",
        "accent": "#f4b183",
        "sparkle": "#fed7aa",
        "metal_name": "Bronze",
    }


@app.get("/badge/{username}.svg")
def get_readme_badge_svg(
    username: str,
    style: Optional[str] = Query(None, description="Optional 'pill' for legacy horizontal badge"),
):
    """Embeddable dynamic GitHub README SVG medal (or ?style=pill) with strict XML escaping and 30m caching."""
    profile = fetch_public_profile_by_username(username)
    safe_user = html.escape(str(username or "Engineer"), quote=True)

    if (style or "").strip().lower() == "pill":
        left_text = "LeeIQ"
        if not profile:
            right_text = "Profile Not Found"
            right_bg = "#1e293b"
            right_fg = "#94a3b8"
            accent_stroke = "#334155"
        else:
            safe_tier = html.escape(str(profile.get("tier") or "Bug Hunter I"), quote=True)
            solves_cnt = int(profile.get("solves") or 0)
            streak_cnt = int(profile.get("streak") or 0)
            right_text = f"★ {safe_tier} • {solves_cnt} Bugs • {streak_cnt}d Streak"
            right_bg = "#0e4429"
            right_fg = "#e2e8f0"
            accent_stroke = "#10b981"

        left_width = 76
        right_width = max(130, int(len(html.unescape(right_text)) * 6.9) + 26)
        total_width = left_width + right_width
        right_center_x = left_width + (right_width / 2.0)

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total_width}" height="28" role="img" aria-label="LeeIQ badge for {safe_user}">
  <title>LeeIQ: {safe_user}</title>
  <defs>
    <clipPath id="r">
      <rect width="{total_width}" height="28" rx="6" fill="#fff"/>
    </clipPath>
  </defs>
  <g clip-path="url(#r)">
    <rect width="{left_width}" height="28" fill="#0d1117"/>
    <rect x="{left_width}" width="{right_width}" height="28" fill="{right_bg}"/>
  </g>
  <rect x="0.5" y="0.5" width="{total_width - 1}" height="27" rx="5.5" fill="none" stroke="{accent_stroke}" stroke-opacity="0.65"/>
  <circle cx="14" cy="14" r="4" fill="#10b981"/>
  <g font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11" font-weight="600" text-rendering="geometricPrecision">
    <text x="24" y="18" fill="#10b981">{left_text}</text>
    <text x="{right_center_x:.1f}" y="18" fill="{right_fg}" text-anchor="middle">{right_text}</text>
  </g>
</svg>"""
        return Response(
            content=svg,
            media_type="image/svg+xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=1800"},
        )

    # Default: Collectible Circular Achievement Medal SVG (180x210)
    if not profile:
        pal = _badge_tier_palette(0, found=False)
        tier_line = "PROFILE NOT FOUND"
        stats_line = "LEEIQ  •  UNRANKED"
    else:
        solves_cnt = int(profile.get("solves") or 0)
        streak_cnt = int(profile.get("streak") or 0)
        raw_tier = str(profile.get("tier") or "Bug Hunter I").strip().upper()
        tier_line = html.escape(raw_tier, quote=True)
        stats_line = f"{solves_cnt} BUGS  •  {streak_cnt}D STREAK"
        pal = _badge_tier_palette(solves_cnt, found=True)

    tier_font_size = "10.5" if len(html.unescape(tier_line)) <= 16 else "9.2"

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="180" height="210" viewBox="0 0 180 210" role="img" aria-label="LeeIQ {pal['metal_name']} Achievement Medal for {safe_user}">
  <title>LeeIQ Medal — {safe_user} ({tier_line})</title>
  <defs>
    <linearGradient id="rim-grad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{pal['c1']}"/>
      <stop offset="50%" stop-color="{pal['c2']}"/>
      <stop offset="100%" stop-color="{pal['c3']}"/>
    </linearGradient>
    <linearGradient id="rim-bevel" x1="100%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0.45"/>
      <stop offset="50%" stop-color="#000000" stop-opacity="0.15"/>
      <stop offset="100%" stop-color="#ffffff" stop-opacity="0.25"/>
    </linearGradient>
    <radialGradient id="crest-grad" cx="42%" cy="35%" r="65%">
      <stop offset="0%" stop-color="#1e293b"/>
      <stop offset="100%" stop-color="#0b1120"/>
    </radialGradient>
    <linearGradient id="ribbon-bg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#141b26"/>
      <stop offset="100%" stop-color="#090d14"/>
    </linearGradient>
    <filter id="medal-shadow" x="-15%" y="-15%" width="130%" height="130%">
      <feDropShadow dx="0" dy="5" stdDeviation="5" flood-color="#000000" flood-opacity="0.65"/>
    </filter>
  </defs>

  <!-- Outer Metallic Medal Ring -->
  <circle cx="90" cy="86" r="68" fill="url(#rim-grad)" filter="url(#medal-shadow)"/>
  <circle cx="90" cy="86" r="64" fill="none" stroke="url(#rim-bevel)" stroke-width="1.5"/>

  <!-- Inner Dark Crest -->
  <circle cx="90" cy="86" r="57" fill="url(#crest-grad)" stroke="#05080f" stroke-width="1.5"/>
  <circle cx="90" cy="86" r="52" fill="none" stroke="url(#rim-grad)" stroke-width="0.75" stroke-opacity="0.35" stroke-dasharray="3 3"/>

  <!-- Glossy Top-Left Glass Specular Highlight -->
  <path d="M 40 70 A 53 53 0 0 1 130 50 A 66 66 0 0 0 43 86 Z" fill="#ffffff" opacity="0.18"/>

  <!-- Top Micro-Label -->
  <text x="90" y="48" fill="{pal['accent']}" font-family="'JetBrains Mono',Consolas,monospace" font-size="8.5" font-weight="700" letter-spacing="2.8" text-anchor="middle" opacity="0.9">LEEIQ</text>

  <!-- Center Vector Bug-Shield / Terminal Crest -->
  <g transform="translate(90, 88)">
    <!-- Shield Body -->
    <path d="M 0 -24 L 22 -15 L 22 4 C 22 18 11 26 0 30 C -11 26 -22 18 -22 4 L -22 -15 Z"
          fill="#0d1422" stroke="url(#rim-grad)" stroke-width="2.4" stroke-linejoin="round"/>
    <!-- Inner Shield Highlight -->
    <path d="M 0 -19 L 17 -12 L 17 3 C 17 14 8 20 0 24 C -8 20 -17 14 -17 3 L -17 -12 Z"
          fill="url(#rim-grad)" fill-opacity="0.12"/>
    <!-- Terminal Prompt & Patch Check inside Shield -->
    <path d="M -9 -3 L -2 3 L -9 9" fill="none" stroke="url(#rim-grad)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
    <line x1="1" y1="9" x2="10" y2="9" stroke="{pal['accent']}" stroke-width="2.4" stroke-linecap="round"/>
    <!-- Subtle Bug Antennae Crown -->
    <path d="M -6 -25 L -10 -30 M 6 -25 L 10 -30" stroke="url(#rim-grad)" stroke-width="1.8" stroke-linecap="round"/>
  </g>

  <!-- Sparkling Star Accents -->
  <path d="M 49 69 L 51 73 L 55 75 L 51 77 L 49 81 L 47 77 L 43 75 L 47 73 Z" fill="{pal['sparkle']}" opacity="0.9"/>
  <path d="M 131 62 L 132.5 65.5 L 136 67 L 132.5 68.5 L 131 72 L 129.5 68.5 L 126 67 L 129.5 65.5 Z" fill="{pal['sparkle']}" opacity="0.85"/>
  <circle cx="52" cy="108" r="1.5" fill="{pal['sparkle']}" opacity="0.65"/>
  <circle cx="129" cy="106" r="1.5" fill="{pal['sparkle']}" opacity="0.65"/>

  <!-- Bottom Overlapping Ribbon Banner -->
  <g filter="url(#medal-shadow)">
    <rect x="12" y="139" width="156" height="54" rx="10" fill="url(#ribbon-bg)" stroke="url(#rim-grad)" stroke-width="1.8"/>
    <line x1="22" y1="143" x2="158" y2="143" stroke="#ffffff" stroke-opacity="0.08" stroke-width="1"/>
  </g>

  <text x="90" y="161" fill="{pal['accent']}" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="{tier_font_size}" font-weight="700" letter-spacing="0.8" text-anchor="middle" text-rendering="geometricPrecision">{tier_line}</text>
  <text x="90" y="180" fill="#cbd5e1" font-family="'JetBrains Mono',Consolas,monospace" font-size="9.5" font-weight="600" letter-spacing="0.4" text-anchor="middle" text-rendering="geometricPrecision">{stats_line}</text>
</svg>"""

    return Response(
        content=svg,
        media_type="image/svg+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=1800"},
    )