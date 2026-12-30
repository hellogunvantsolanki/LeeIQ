from collections import OrderedDict, deque
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple

from core.config import (
    _AI_CACHE_MAX_SIZE,
    _DEFAULT_NO_BONUS_SECONDS,
    _MAX_SOLVE_ELAPSED_SECONDS,
    _SOLVE_START_MAX_SIZE,
)
from database import normalize_mode

# Thread-safe rate limiters (protects OnlineCompiler & Gemini quotas)
_RUN_RATE_LOCK = threading.Lock()
_RUN_RATE_BUCKETS: Dict[str, Deque[float]] = {}

_AI_RATE_LOCK = threading.Lock()
_AI_RATE_BUCKETS: Dict[str, Deque[float]] = {}

_AI_LIVE_USER_MIN_LOCK = threading.Lock()
_AI_LIVE_USER_MIN_BUCKETS: Dict[str, Deque[float]] = {}

# Daily quota for live Gemini AI synthesis (per-user UTC day cap + optional global cap)
_AI_LIVE_LOCK = threading.Lock()
_AI_LIVE_DAILY_BUCKETS: Dict[str, Deque[float]] = {}
_AI_LIVE_GLOBAL_BUCKET: Deque[float] = deque()

_HINT_RATE_LOCK = threading.Lock()
_HINT_RATE_BUCKETS: Dict[str, Deque[float]] = {}

_REVIEW_RATE_LOCK = threading.Lock()
_REVIEW_RATE_BUCKETS: Dict[str, Deque[float]] = {}

_SUBMIT_RATE_LOCK = threading.Lock()
_SUBMIT_RATE_BUCKETS: Dict[str, Deque[float]] = {}

_PUBLIC_PROFILE_RATE_LOCK = threading.Lock()
_PUBLIC_PROFILE_RATE_BUCKETS: Dict[str, Deque[float]] = {}

# Bounded server-side solve-start tracker (prevents client-forged time_seconds speed bonuses)
_SOLVE_START_LOCK = threading.Lock()
_solve_start_times: "OrderedDict[Tuple[str, str, int], float]" = OrderedDict()

# Single-flight lock so at most 1 background AI refill runs at a time
_AI_REFILL_LOCK = threading.Lock()

# Thread-safe bounded LRU cache for AI problems (fast server-side lookup for /submit-patch & /get-hint)
_AI_CACHE_LOCK = threading.Lock()
_ai_problems_cache: "OrderedDict[int, Dict[str, Any]]" = OrderedDict()

# Category summary cache keyed by mode with 60s TTL (always mutate in-place via .clear())
_categories_cache: Dict[str, Dict[str, Any]] = {}
_categories_cache_ts: Dict[str, float] = {}


def clear_categories_cache() -> None:
    """Clears category caches in-place so all module references stay synchronized."""
    _categories_cache.clear()
    _categories_cache_ts.clear()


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
