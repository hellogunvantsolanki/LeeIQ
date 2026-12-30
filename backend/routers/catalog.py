import json
import logging
import time
from typing import Any, Dict, Optional, Set, Tuple

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from core.auth import _get_optional_verified_user, _require_verified_user
from core.config import _CATEGORIES_CACHE_TTL
from core.problems import (
    _build_locked_interview_payload,
    _get_daily_window_ist,
    _has_solved_daily_today,
    _sanitize_problem_for_client,
    _validate_filters_or_400,
)
from core.rate_limit import _get_client_ip
from core.state import _categories_cache, _categories_cache_ts, _record_solve_start
from database import (
    fetch_catalog_problem_by_id,
    fetch_categories_summary,
    fetch_daily_catalog_problem,
    fetch_problem_eval_data,
    fetch_random_problem,
    fetch_user_solve_history,
    get_valid_active_interview_session,
    list_catalog_problems_snapshot,
    normalize_difficulty_label,
    normalize_mode,
    start_or_get_interview_session,
    validate_bug_category_filter,
    validate_sector_filter,
)
from runner import _resolve_language_config, capture_service_exception, normalize_language_key
from schemas import StartSessionRequest
from translator import get_or_translate_problem_code_async

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/categories")
@router.get("/api/categories")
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


@router.get("/daily-challenge")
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


@router.get("/get-problem")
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


@router.get("/problems")
@router.get("/api/problems")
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


@router.get("/problems/{problem_id}")
@router.get("/api/problems/{problem_id}")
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


@router.post("/api/sessions/start")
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
