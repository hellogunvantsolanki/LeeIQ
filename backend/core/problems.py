from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import logging
import sqlite3
import tokenize
from typing import Any, Dict, Optional, Set, Tuple

from fastapi import HTTPException

from database import (
    VALID_MODES,
    ensure_catalog_concurrency_pragmas,
    fetch_user_solve_history,
    get_cached_catalog_snapshot,
    get_interview_time_limit_seconds,
    mark_ai_problem_seen,
    normalize_difficulty_label,
    record_user_solve,
    reset_user_streak,
    validate_category_filter,
    validate_difficulty_filter,
)
from runner import strip_language_comments

logger = logging.getLogger(__name__)

_IST_TZ = timezone(timedelta(hours=5, minutes=30))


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
    """Configures catalog SQLite concurrency PRAGMAs and pre-warms read-only caches in memory."""
    ensure_catalog_concurrency_pragmas()
    for catalog_mode in VALID_MODES:
        try:
            get_cached_catalog_snapshot(catalog_mode)
        except Exception as exc:
            logger.warning("Could not pre-warm %s catalog cache: %s", catalog_mode, exc)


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
