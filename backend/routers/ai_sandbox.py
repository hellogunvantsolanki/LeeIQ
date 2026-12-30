import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Header, HTTPException, Query, Request

from ai_generator import GeminiQuotaExhaustedError, generate_ai_bug_challenge, review_user_patch
from core.auth import _get_optional_verified_user, _require_verified_user
from core.config import (
    _AI_LIVE_USER_MAX_PER_MIN,
    _AI_MAX_PER_MIN,
    _AI_MIN_INTERVAL_SEC,
    _AI_POOL_MIN_BUFFER,
    _HINT_MAX_PER_MIN,
    _HINT_MIN_INTERVAL_SEC,
    _REVIEW_MAX_PER_MIN,
    _REVIEW_MIN_INTERVAL_SEC,
)
from core.problems import (
    _bg_mark_seen,
    _sanitize_problem_for_client,
    _validate_filters_or_400,
)
from core.rate_limit import (
    _check_bucket_rate_limit,
    _check_live_ai_quota,
    _get_client_ip,
    _rollback_live_ai_quota,
)
from core.state import (
    _AI_LIVE_USER_MIN_BUCKETS,
    _AI_LIVE_USER_MIN_LOCK,
    _AI_RATE_BUCKETS,
    _AI_RATE_LOCK,
    _AI_REFILL_LOCK,
    _HINT_RATE_BUCKETS,
    _HINT_RATE_LOCK,
    _REVIEW_RATE_BUCKETS,
    _REVIEW_RATE_LOCK,
    _cache_ai_problem,
    _get_cached_ai_problem,
    _record_solve_start,
    clear_categories_cache,
)
from database import (
    claim_next_unseen_ai_problem_rpc,
    fetch_ai_problem_by_id,
    fetch_catalog_problem_by_id,
    fetch_problem_hint,
    fetch_unseen_ai_problem,
    get_valid_active_interview_session,
    has_supabase_service_key,
    normalize_ai_language,
    normalize_ai_wildcard,
    normalize_mode,
    save_ai_problem_to_pool,
)
from runner import _resolve_language_config, capture_service_exception, strip_language_comments
from schemas import GenerateAIProblemRequest, HintRequest, ReviewPatchRequest

logger = logging.getLogger(__name__)
router = APIRouter()


def _bg_refill_ai_pool(category: Optional[str], difficulty: Optional[str]) -> None:
    """Single-flight background refill: adds 1 verified AI bug into Supabase without blocking users."""
    if not has_supabase_service_key():
        return
    if not _AI_REFILL_LOCK.acquire(blocking=False):
        return
    try:
        new_prob = generate_ai_bug_challenge(category=category, difficulty=difficulty)
        _cache_ai_problem(new_prob)
        clear_categories_cache()
    except Exception as exc:
        logger.warning("Background AI pool refill failed: %s", exc)
        capture_service_exception(exc, service="gemini_pool_refill")
    finally:
        _AI_REFILL_LOCK.release()


@router.post("/generate-ai-problem")
def create_ai_problem(
    request: Request,
    background_tasks: BackgroundTasks,
    payload: Optional[GenerateAIProblemRequest] = Body(None),
    category: Optional[str] = Query(None, max_length=64),
    difficulty: Optional[str] = Query(None, max_length=32),
    language: Optional[str] = Query(None, max_length=32),
    user_id: Optional[str] = Query(None, max_length=128),  # Ignored in favor of verified JWT
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Shared Unseen AI Pool (Authenticated Only):
    1) Strictly requires a valid Supabase Bearer token before any pool lookup or LLM call.
    2) Atomically claims an unseen problem via Supabase RPC get_next_unseen_ai_problem
       (falling back to fetch_unseen_ai_problem if the RPC isn't deployed yet), only calling the LLM on miss.
    """
    verified_user, access_token = _require_verified_user(
        authorization,
        missing_detail="Please sign in to use AI Sandbox challenges.",
    )
    verified_uid = verified_user["id"]
    actor_key = f"u:{verified_uid}"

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

    # ── Authenticated user: atomic RPC claim -> fallback -> LLM on miss ──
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

    # ── Pool exhausted -> Fresh LLM generation ──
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
        clear_categories_cache()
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


@router.post("/get-hint")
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


@router.post("/review-patch")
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
