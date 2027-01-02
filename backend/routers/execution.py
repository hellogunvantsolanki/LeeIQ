from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from core.auth import _get_optional_verified_user, _require_verified_user
from core.config import (
    _RUN_MAX_PER_MIN,
    _SUBMIT_MAX_PER_MIN,
    _get_run_cooldown_sec,
    _get_submit_cooldown_sec,
)
from core.problems import _get_daily_window_ist, _has_solved_daily_today
from core.rate_limit import _check_bucket_rate_limit, _get_client_ip
from core.state import (
    _RUN_RATE_BUCKETS,
    _RUN_RATE_LOCK,
    _SUBMIT_RATE_BUCKETS,
    _SUBMIT_RATE_LOCK,
    _cache_ai_problem,
    _consume_solve_elapsed_seconds,
    _get_cached_ai_problem,
)
from database import (
    INTERVIEW_GRACE_SECONDS,
    _parse_utc_dt,
    acquire_user_submit_lock,
    fetch_ai_problem_by_id,
    fetch_daily_catalog_problem,
    fetch_problem_eval_data,
    fetch_real_world_post_solve_details,
    finalize_interview_session,
    get_interview_session_for_submit,
    is_unranked_ai_entry,
    normalize_mode,
    record_submission_log,
    record_unranked_ai_solve,
    record_user_solve,
)
from runner import (
    _resolve_language_config,
    capture_service_exception,
    evaluate_patch,
    evaluate_patch_async,
    normalize_language_key,
    run_custom_code,
    strip_language_comments,
    validate_minimal_patch,
)
from schemas import RunCodeRequest, SubmitPatchRequest
from translator import get_cached_translation, get_or_translate_problem_code_async

logger = logging.getLogger(__name__)
router = APIRouter()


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


@router.post("/run-code")
@router.post("/run")
@router.post("/api/run")
async def run_code(
    payload: RunCodeRequest,
    request: Request,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Safe Test Run sandbox: executes user code with custom stdin inside the multi-runtime sandbox.
    Rate-limited per authenticated user ID (or client IP for guests) via RUN_COOLDOWN_SEC.
    Never modifies streaks or writes to Supabase.
    """
    client_ip = _get_client_ip(request)
    actor_key = f"ip:{client_ip}"
    if authorization:
        verified_user, _ = await run_in_threadpool(_get_optional_verified_user, authorization)
        if verified_user and verified_user.get("id"):
            actor_key = f"u:{verified_user['id']}"

    _check_bucket_rate_limit(
        lock=_RUN_RATE_LOCK,
        buckets=_RUN_RATE_BUCKETS,
        client_ip=actor_key,
        min_interval=_get_run_cooldown_sec(),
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


def _prepare_submit_context(
    problem_id: int,
    submit_mode: str,
    canonical_lang: str,
) -> Tuple[Any, Optional[str], Optional[str]]:
    """Resolves problem tests/starter/cached translation in a worker thread."""
    starter_code, test_cases, translated_starter = _resolve_problem_starter_and_cache(
        problem_id=problem_id,
        mode=submit_mode,
        canonical_lang=canonical_lang,
    )
    if not test_cases:
        raise HTTPException(status_code=404, detail="Problem test cases not found on server.")

    return test_cases, starter_code, translated_starter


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


@router.post("/submit-patch")
@router.post("/submit")
@router.post("/api/submit")
async def submit_patch(
    payload: SubmitPatchRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """
    Hardened patch judge:
    - Rate-limited per authenticated user ID (fallback: client IP) via SUBMIT_COOLDOWN_SEC (4.0s default, 15/min cap).
    - Never trusts client-supplied user_id, test_cases, elapsed_seconds, time_taken, or passed flags.
    - Enforces server-side timed sessions for Interview mode and idempotent XP per (user_id, mode, problem_id).
    """
    client_ip = _get_client_ip(request)
    submit_cooldown = _get_submit_cooldown_sec()
    submit_wait_msg = "Please wait a moment before submitting again."
    submit_cap_msg = "Submission rate limit reached (15/min). Wait a moment and try again."

    # Resolve verified caller first (fast in-memory cache hit for active users) so NAT peers
    # have independent cooldowns; fall back to client IP when unauthenticated or token invalid.
    verified_user: Optional[Dict[str, Any]] = None
    verified_token: Optional[str] = None
    if authorization:
        try:
            verified_user, verified_token = await run_in_threadpool(
                _require_verified_user,
                authorization,
            )
        except HTTPException as exc:
            if exc.status_code == 401:
                _check_bucket_rate_limit(
                    lock=_SUBMIT_RATE_LOCK,
                    buckets=_SUBMIT_RATE_BUCKETS,
                    client_ip=f"ip:{client_ip}",
                    min_interval=submit_cooldown,
                    max_per_min=_SUBMIT_MAX_PER_MIN,
                    wait_msg=submit_wait_msg,
                    cap_msg=submit_cap_msg,
                )
            raise

    actor_key = f"u:{verified_user['id']}" if (verified_user and verified_user.get("id")) else f"ip:{client_ip}"
    _check_bucket_rate_limit(
        lock=_SUBMIT_RATE_LOCK,
        buckets=_SUBMIT_RATE_BUCKETS,
        client_ip=actor_key,
        min_interval=submit_cooldown,
        max_per_min=_SUBMIT_MAX_PER_MIN,
        wait_msg=submit_wait_msg,
        cap_msg=submit_cap_msg,
    )

    if not verified_user or not verified_token:
        raise HTTPException(status_code=401, detail="Missing access token.")

    verified_uid = verified_user["id"]
    verified_name = verified_user.get("username") or "Engineer"

    if not payload.problem_id:
        raise HTTPException(status_code=400, detail="Missing problem_id.")

    submit_mode = normalize_mode(getattr(payload, "mode", None))
    submit_lang = getattr(payload, "language", "python") or "python"
    try:
        canonical_lang, _ = _resolve_language_config(submit_lang)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    (
        test_cases,
        starter_code,
        translated_starter,
    ) = await run_in_threadpool(
        _prepare_submit_context,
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
        result = await evaluate_patch_async(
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
