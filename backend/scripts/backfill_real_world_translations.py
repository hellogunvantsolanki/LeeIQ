"""Offline script to pre-translate all Real World Bugs into 5 target languages.

Reads all rows from backend/real_world_problems.db and translates any missing
(problem_id, language) pairs across java, cpp, go, javascript, typescript into
backend/language_variants.db (mode = 'real_world') using LeeIQ's translator.
Commits after every insert so the script is 100% resumable.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from dotenv import load_dotenv

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
REAL_WORLD_DB = BACKEND_DIR / "real_world_problems.db"
VARIANTS_DB = BACKEND_DIR / "language_variants.db"
MODE = "real_world"
TARGET_LANGUAGES: Tuple[str, ...] = (
    "java",
    "cpp",
    "go",
    "javascript",
    "typescript",
)
RETRY_BACKOFFS_SEC: Tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 32.0)

load_dotenv(BACKEND_DIR / ".env")
os.chdir(BACKEND_DIR)
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import translator  # noqa: E402


def _strip_residual_fences(code: str) -> str:
    """Strip any markdown code fences that may remain around translated code."""
    text = (code or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_+-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _parse_test_cases(raw_test_cases: Any) -> Optional[List[Dict[str, Any]]]:
    """Parse stored JSON test_cases into a list of dicts when available."""
    if not raw_test_cases:
        return None
    if isinstance(raw_test_cases, list):
        return raw_test_cases
    try:
        parsed = json.loads(str(raw_test_cases))
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


def _is_retryable_error(exc: Exception) -> bool:
    """Return True if an exception looks like a rate-limit or transient API failure."""
    msg = str(exc).lower()
    retry_markers = (
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "500",
        "502",
        "503",
        "504",
        "unavailable",
        "timeout",
        "timed out",
        "connection",
        "temporarily",
        "exhausted all translation models",
        "gemini",
    )
    return any(marker in msg for marker in retry_markers)


def _translate_with_backoff(
    lang: str,
    buggy_code: str,
    title: str,
    description: str,
    test_cases: Optional[List[Dict[str, Any]]],
) -> str:
    """Call translator._translate_via_gemini with exponential backoff retries."""
    last_exc: Optional[Exception] = None
    attempts = len(RETRY_BACKOFFS_SEC) + 1
    for attempt in range(attempts):
        try:
            raw = translator._translate_via_gemini(
                canonical_lang=lang,
                python_buggy_code=buggy_code,
                title=title,
                description=description,
                test_cases=test_cases,
            )
            cleaned = _strip_residual_fences(raw)
            if not cleaned:
                raise RuntimeError(f"Empty translation returned for {lang}")
            return cleaned
        except Exception as exc:
            last_exc = exc
            if attempt >= len(RETRY_BACKOFFS_SEC) or not _is_retryable_error(exc):
                raise
            delay = RETRY_BACKOFFS_SEC[attempt]
            print(
                f"  [retry {attempt + 1}/{len(RETRY_BACKOFFS_SEC)}] {lang} failed ({exc}); sleeping {delay:.0f}s...",
                flush=True,
            )
            time.sleep(delay)
    raise RuntimeError(f"Translation failed for {lang}: {last_exc}")


def main() -> int:
    if not REAL_WORLD_DB.exists():
        print(f"ERROR: Missing {REAL_WORLD_DB}", file=sys.stderr)
        return 1

    rw_conn = sqlite3.connect(str(REAL_WORLD_DB))
    rw_conn.row_factory = sqlite3.Row
    try:
        problems = rw_conn.execute(
            "SELECT id, title, description, buggy_code, test_cases FROM problems ORDER BY id ASC"
        ).fetchall()
    finally:
        rw_conn.close()

    var_conn = sqlite3.connect(str(VARIANTS_DB))
    try:
        var_conn.execute(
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
        var_conn.commit()

        existing_rows = var_conn.execute(
            "SELECT problem_id, language FROM problem_translations WHERE mode = ?",
            (MODE,),
        ).fetchall()
        existing_pairs: Set[Tuple[int, str]] = {
            (int(pid), str(lang).lower()) for pid, lang in existing_rows
        }

        missing_tasks: List[Tuple[sqlite3.Row, str]] = []
        for row in problems:
            pid = int(row["id"])
            for lang in TARGET_LANGUAGES:
                if (pid, lang) not in existing_pairs:
                    missing_tasks.append((row, lang))

        total_problems = len(problems)
        expected_total = total_problems * len(TARGET_LANGUAGES)
        print("=== Real World Translations Pre-Flight Summary ===", flush=True)
        print(f"Total problems in real_world_problems.db: {total_problems}", flush=True)
        print(f"Expected total variants (N * 5):          {expected_total}", flush=True)
        print(f"Existing '{MODE}' rows in variants DB:  {len(existing_rows)}", flush=True)
        print(f"Missing (problem_id, language) pairs:     {len(missing_tasks)}", flush=True)
        print("==================================================", flush=True)

        if not missing_tasks:
            print("All Real World translations are already present. Nothing to do.", flush=True)
            return 0

        inserted = 0
        failed: List[Tuple[int, str, str]] = []

        for idx, (row, lang) in enumerate(missing_tasks, start=1):
            pid = int(row["id"])
            title = str(row["title"] or "")
            description = str(row["description"] or "")
            buggy_code = str(row["buggy_code"] or "")
            parsed_tests = _parse_test_cases(row["test_cases"])

            print(
                f"[{idx}/{len(missing_tasks)}] Translating problem #{pid} ({title}) -> {lang}...",
                flush=True,
            )
            try:
                translated = _translate_with_backoff(
                    lang=lang,
                    buggy_code=buggy_code,
                    title=title,
                    description=description,
                    test_cases=parsed_tests,
                )
                cur = var_conn.execute(
                    """
                    INSERT OR IGNORE INTO problem_translations (mode, problem_id, language, buggy_code)
                    VALUES (?, ?, ?, ?)
                    """,
                    (MODE, pid, lang, translated),
                )
                var_conn.commit()
                if cur.rowcount > 0:
                    inserted += 1
                    print(
                        f"  -> OK (#{pid} {lang}, {len(translated)} chars, committed)",
                        flush=True,
                    )
                else:
                    print(
                        f"  -> SKIPPED (#{pid} {lang} already inserted)",
                        flush=True,
                    )
            except Exception as exc:
                err_msg = str(exc)
                failed.append((pid, lang, err_msg))
                print(f"  -> FAILED (#{pid} {lang}): {err_msg}", flush=True)

        print("\n=== Backfill Run Summary ===", flush=True)
        print(f"Inserted: {inserted}", flush=True)
        print(f"Failed:   {len(failed)}", flush=True)
        if failed:
            for pid, lang, err_msg in failed:
                print(f"  - #{pid} ({lang}): {err_msg}", flush=True)
            return 1
        return 0
    finally:
        var_conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
