"""Clean-room synthesize, verify, and import SWE-bench Verified bugs for LeeIQ Real World Mode."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from dotenv import load_dotenv
from google import genai
from google.genai import types

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(BACKEND_DIR / ".env")
os.environ.setdefault("ALLOW_LOCAL_SANDBOX", "true")

import runner  # noqa: E402

CANDIDATES_PATH = SCRIPT_DIR / "swebench_candidates.json"
OUTPUT_PATH = SCRIPT_DIR / "staged_real_world_bugs.json"
PROCESSED_PATH = SCRIPT_DIR / "swebench_processed.json"
REAL_WORLD_DB_PATH = BACKEND_DIR / "real_world_problems.db"

ALLOWED_SECTORS = (
    "Fintech",
    "SaaS Security",
    "E-Commerce",
    "Healthcare",
    "Cloud & Infra",
    "Logistics",
)
ALLOWED_DIFFICULTIES = ("Medium", "Hard")

SEEDED_FIRST_RUN: Dict[str, str] = {
    "psf__requests-6028": "REJECTED",
    "django__django-10097": "VERIFIED",
    "django__django-16429": "REJECTED",
    "django__django-12143": "VERIFIED",
    "django__django-11477": "VERIFIED",
    "django__django-14493": "REJECTED",
    "django__django-17029": "VERIFIED",
    "sphinx-doc__sphinx-8269": "VERIFIED",
    "django__django-13670": "VERIFIED",
    "django__django-16612": "VERIFIED",
}

GEMINI_MODELS = (
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-3.1-flash-lite",
)

RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "sector": {"type": "STRING"},
        "difficulty": {"type": "STRING"},
        "bug_category": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "description": {"type": "STRING"},
        "buggy_code": {"type": "STRING"},
        "fixed_code": {"type": "STRING"},
        "hint": {"type": "STRING"},
        "root_cause": {"type": "STRING"},
        "followup_question": {"type": "STRING"},
        "test_cases": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "input": {"type": "STRING"},
                    "expected_output": {"type": "STRING"},
                },
                "required": ["input", "expected_output"],
            },
        },
    },
    "required": [
        "title",
        "sector",
        "difficulty",
        "bug_category",
        "tags",
        "description",
        "buggy_code",
        "fixed_code",
        "hint",
        "root_cause",
        "followup_question",
        "test_cases",
    ],
}

_SPOILER_LINE_RE = re.compile(r"^\s*#\s*(?:bug|fix|hint|spoiler|todo|note)\b.*$", re.I)


class GeminiQuotaOrOutageError(RuntimeError):
    """Raised when Gemini fails purely due to API quota/outage rather than bad code."""


def load_gemini_client() -> genai.Client:
    for key_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "VITE_GEMINI_API_KEY", "API_KEY"):
        val = (os.getenv(key_name) or "").strip()
        if val:
            return genai.Client(
                api_key=val,
                http_options=types.HttpOptions(api_version="v1beta", timeout=35000),
            )
    raise RuntimeError("Missing GEMINI_API_KEY / GOOGLE_API_KEY in backend/.env")


def strip_spoilers(code: str) -> str:
    cleaned_lines = [
        line for line in (code or "").replace("\r\n", "\n").split("\n")
        if not _SPOILER_LINE_RE.match(line)
    ]
    return "\n".join(cleaned_lines).strip() + "\n"


def normalize_sector(raw_sector: str) -> str:
    val = (raw_sector or "").strip().lower()
    mapping = {
        "fintech": "Fintech",
        "fintech & payments": "Fintech",
        "saas security": "SaaS Security",
        "saas & api security (owasp)": "SaaS Security",
        "saas": "SaaS Security",
        "security": "SaaS Security",
        "e-commerce": "E-Commerce",
        "e-commerce & retail": "E-Commerce",
        "ecommerce": "E-Commerce",
        "healthcare": "Healthcare",
        "healthcare & compliance": "Healthcare",
        "cloud & infra": "Cloud & Infra",
        "cloud": "Cloud & Infra",
        "infra": "Cloud & Infra",
        "logistics": "Logistics",
        "logistics & booking": "Logistics",
    }
    if val in mapping:
        return mapping[val]
    for s in ALLOWED_SECTORS:
        if s.lower() in val:
            return s
    return "Cloud & Infra"


def normalize_difficulty(raw_diff: str) -> str:
    val = (raw_diff or "").strip().lower()
    if val == "hard":
        return "Hard"
    return "Medium"


def ensure_json_str(value: object) -> str:
    if isinstance(value, str):
        parsed = json.loads(value)
        return json.dumps(parsed)
    return json.dumps(value)


def get_db_stats(conn: sqlite3.Connection) -> Tuple[int, Dict[str, int], Dict[str, int], Set[str]]:
    """Return total rows, per-sector counts, Medium/Hard counts, and lowercased existing titles."""
    total = int(conn.execute("SELECT COUNT(*) FROM problems").fetchone()[0])
    sector_counts: Dict[str, int] = {s: 0 for s in ALLOWED_SECTORS}
    for sec, cnt in conn.execute("SELECT sector, COUNT(*) FROM problems GROUP BY sector").fetchall():
        norm = normalize_sector(str(sec or ""))
        sector_counts[norm] = sector_counts.get(norm, 0) + int(cnt)

    diff_counts: Dict[str, int] = {"Medium": 0, "Hard": 0, "Easy": 0}
    for diff, cnt in conn.execute("SELECT difficulty, COUNT(*) FROM problems GROUP BY difficulty").fetchall():
        key = str(diff or "").strip()
        diff_counts[key] = diff_counts.get(key, 0) + int(cnt)

    titles = {
        str(r[0] or "").strip().lower()
        for r in conn.execute("SELECT title FROM problems").fetchall()
        if str(r[0] or "").strip()
    }
    return total, sector_counts, diff_counts, titles


def insert_problem_into_db(conn: sqlite3.Connection, item: Dict[str, Any]) -> bool:
    """Insert one verified problem immediately using INSERT OR IGNORE and commit."""
    tags_str = ensure_json_str(item.get("tags", "[]"))
    test_cases_str = ensure_json_str(item.get("test_cases", "[]"))
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO problems (
            title, difficulty, category, sector, bug_category, tags,
            description, buggy_code, fixed_code, hint, root_cause,
            followup_question, test_cases, language
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(item["title"]).strip(),
            str(item["difficulty"]).strip(),
            str(item["category"]).strip(),
            str(item["sector"]).strip(),
            str(item["bug_category"]).strip(),
            tags_str,
            str(item["description"]).strip(),
            str(item["buggy_code"]),
            str(item["fixed_code"]),
            str(item["hint"]).strip(),
            str(item["root_cause"]).strip(),
            str(item["followup_question"]).strip(),
            test_cases_str,
            "python",
        ),
    )
    conn.commit()
    return cur.rowcount > 0


def sync_staged_into_db(conn: sqlite3.Connection, staged: List[Dict[str, Any]]) -> int:
    """Ensure any previously staged verified items are imported into real_world_problems.db."""
    imported = 0
    for item in staged:
        if insert_problem_into_db(conn, item):
            imported += 1
    return imported


def build_balance_guidance(sector_counts: Dict[str, int], diff_counts: Dict[str, int]) -> Tuple[str, str]:
    sorted_sectors = sorted(ALLOWED_SECTORS, key=lambda s: (sector_counts.get(s, 0), s))
    lowest_sectors = ", ".join(f"`{s}` ({sector_counts.get(s, 0)})" for s in sorted_sectors[:3])
    all_counts = ", ".join(f"{s}: {sector_counts.get(s, 0)}" for s in ALLOWED_SECTORS)
    sector_hint = (
        f"Current catalog balance -> {all_counts}. "
        f"Prefer framing the domain around one of the underrepresented sectors ({lowest_sectors}) whenever natural for this bug."
    )

    med = diff_counts.get("Medium", 0)
    hard = diff_counts.get("Hard", 0)
    mh_total = max(1, med + hard)
    hard_pct = (hard / mh_total) * 100.0
    if hard_pct < 26.0:
        diff_hint = (
            f"Target ~70% `Medium` / ~30% `Hard` (currently {hard_pct:.0f}% Hard). "
            "Prefer `Hard` if the bug involves multi-state, subtle edge cases, security validation, caching, or algorithmic subtleties."
        )
    elif hard_pct > 34.0:
        diff_hint = (
            f"Target ~70% `Medium` / ~30% `Hard` (currently {hard_pct:.0f}% Hard). "
            "Prefer `Medium`."
        )
    else:
        diff_hint = (
            f"Target ~70% `Medium` / ~30% `Hard` (currently {hard_pct:.0f}% Hard). "
            "Choose `Hard` for subtle multi-state/security/regex logic, or `Medium` for focused validation/parsing/edge-case bugs."
        )
    return sector_hint, diff_hint


def build_prompt(
    candidate: Dict[str, Any],
    sector_hint: str,
    diff_hint: str,
    retry_feedback: Optional[str] = None,
) -> str:
    feedback_section = ""
    if retry_feedback:
        feedback_section = (
            "\n\nPREVIOUS ATTEMPT FAILED VERIFICATION WITH THIS ERROR:\n"
            f"{retry_feedback}\n"
            "Fix the code and/or expected_output values completely so all verification checks pass.\n"
        )

    return f"""You are designing a clean-room production debugging challenge for LeeIQ's Real World Mode, inspired by the real SWE-bench bug below.

SWE-bench Reference Bug:
- instance_id: {candidate['instance_id']}
- repo: {candidate['repo']}
- problem_statement:
{candidate['problem_statement'][:3200]}

- patch:
{candidate['patch'][:2600]}

- test_patch (behavior clues only):
{candidate['test_patch'][:1800]}
{feedback_section}
REQUIREMENTS (FOLLOW EVERY RULE STRICTLY):
1. Clean-Room Domain Adaptation & Classification:
   - Frame the incident as a realistic production backend/infrastructure Python service issue (do NOT mention Django, Requests, Flask, Pytest, Sphinx, Scikit-learn, Xarray, Astropy, or SWE-bench by name).
   - Keep the EXACT underlying bug mechanic and surgical fix (1–12 changed lines) from the patch above.
   - `sector`: Choose the SINGLE most fitting sector from EXACTLY this list: `Fintech`, `SaaS Security`, `E-Commerce`, `Healthcare`, `Cloud & Infra`, `Logistics`.
     {sector_hint}
   - `difficulty`: Choose EXACTLY `Medium` or `Hard`.
     {diff_hint}
   - `title`: Concise Title Case production incident title (4–8 words, unique and descriptive).
   - `bug_category`: Short 1–3 word category (e.g., "URL Validation", "Datetime Arithmetic", "Proxy Auth", "Regex Escaping", "Cache Invalidation", "HTTP Redirects", "Query Filtering", "Route Dispatch", "Numeric Precision").
   - `tags`: 3 lowercase string tags.
   - `description`: 2–4 crisp sentences explaining the production incident symptom, plus exact JSON stdin/stdout contract.
2. Self-Contained Python 3.11 Script (`buggy_code` & `fixed_code`):
   - Both MUST be 75–135 lines long (include realistic helper functions, dataclasses/schemas, validation, and batch event processing like a real microservice module).
   - Use ONLY safe Python standard library modules (`sys`, `json`, `re`, `datetime`, `collections`, `dataclasses`, `functools`, `base64`, `hashlib`, `math`, `decimal`, `sqlite3`, `html`, `ipaddress`, `itertools`, `string`).
   - NEVER import or use ANY banned/security-restricted module or built-in: NO `os`, `sys.exit`, `urllib`, `subprocess`, `socket`, `http`, `pathlib`, `shutil`, `tempfile`, `pickle`, `importlib`, `builtins`, `inspect`, `gc`, `eval`, `exec`, `compile`, `open`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`.
   - Write pure-Python URL/query/path parsing using string splits/regexes instead of `urllib`.
   - Read a single JSON payload via `sys.stdin.read()`, run the deterministic service logic, and output a single line via `print(json.dumps(result))` (default `json.dumps` spacing, deterministic key order).
   - Never output cryptographic hashes or current wall-clock timestamps unless deterministic or passed directly in stdin.
   - `buggy_code` and `fixed_code` MUST differ by ONLY 1 to 12 code lines (ideally 1–8 lines; do NOT include spoiler comments like `# BUG` or `# FIX` and do NOT refactor unrelated lines in `fixed_code`).
3. Verification Test Cases (`test_cases`):
   - Provide 4 to 6 deterministic test cases (`{{"input": "<valid JSON string>", "expected_output": "<exact stdout from fixed_code without trailing newline>"}}`).
   - At least 1–2 test cases must pass on BOTH `buggy_code` and `fixed_code` (normal baseline), AND at least 2 test cases must FAIL on `buggy_code` and PASS on `fixed_code` (reproducing the bug!).
   - Verify `expected_output` matches `json.dumps(result)` from `fixed_code` character-for-character!
4. Also provide helpful `hint`, `root_cause`, and `followup_question` fields.
5. Output ONLY a single valid JSON object with EXACTLY these keys:
   - `"title"` (string)
   - `"sector"` (string: one of `Fintech`, `SaaS Security`, `E-Commerce`, `Healthcare`, `Cloud & Infra`, `Logistics`)
   - `"difficulty"` (string: `Medium` or `Hard`)
   - `"bug_category"` (string)
   - `"tags"` (array of 3 strings)
   - `"description"` (string)
   - `"buggy_code"` (string)
   - `"fixed_code"` (string)
   - `"hint"` (string)
   - `"root_cause"` (string)
   - `"followup_question"` (string)
   - `"test_cases"` (array of 4-6 objects `{{"input": "...", "expected_output": "..."}}`)
"""


def call_gemini_generate(
    client: genai.Client,
    prompt: str,
    exhausted_models: Set[str],
) -> Dict[str, Any]:
    last_err: Optional[Exception] = None
    backoff_schedule = (10.0, 25.0, 45.0, 90.0)

    for round_idx in range(len(backoff_schedule) + 1):
        any_usable_model = False
        for model_name in GEMINI_MODELS:
            if model_name in exhausted_models:
                continue
            any_usable_model = True
            try:
                config_kwargs: Dict[str, Any] = {
                    "temperature": 0.4,
                    "response_mime_type": "application/json",
                }
                if model_name.startswith("gemini-2.5"):
                    config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)

                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                raw_text = (resp.text or "").strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S)
                parsed = json.loads(raw_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Gemini response JSON is not an object")
                return parsed
            except Exception as exc:
                last_err = exc
                err_str = str(exc)
                if "404" in err_str or "NOT_FOUND" in err_str:
                    exhausted_models.add(model_name)
                    print(f"  [model] {model_name} 404; skipping.", flush=True)
                    continue
                if (
                    ("429" in err_str or "RESOURCE_EXHAUSTED" in err_str)
                    and ("PerDay" in err_str or "free_tier_requests" in err_str or "limit: 20" in err_str)
                ):
                    exhausted_models.add(model_name)
                    print(f"  [quota] {model_name} hit daily limit; skipping for remainder of run.", flush=True)
                    continue
                if (
                    "429" in err_str
                    or "RESOURCE_EXHAUSTED" in err_str
                    or "503" in err_str
                    or "UNAVAILABLE" in err_str
                    or "timed out" in err_str.lower()
                    or "timeout" in err_str.lower()
                ):
                    print(f"  [model] {model_name} transient ({err_str[:90]}); trying next...", flush=True)
                    continue
                if isinstance(exc, json.JSONDecodeError):
                    raise
                time.sleep(2.0)

        if not any_usable_model:
            raise GeminiQuotaOrOutageError(f"All Gemini models exhausted: {last_err}") from last_err

        if round_idx < len(backoff_schedule):
            wait_sec = backoff_schedule[round_idx]
            print(f"  [backoff] All active models transient/429; sleeping {wait_sec:.0f}s...", flush=True)
            time.sleep(wait_sec)

    raise GeminiQuotaOrOutageError(f"Gemini generation unavailable after backoff: {last_err}") from last_err


def count_per_test_results(code: str, test_cases: List[Dict[str, Any]]) -> Tuple[int, int, str]:
    passed_cnt = 0
    first_err = ""
    for tc in test_cases:
        res = runner.evaluate_patch(user_code=code, test_cases=[tc], language="python")
        if res.get("passed"):
            passed_cnt += 1
        elif not first_err:
            first_err = str(res.get("message") or "failed")
    total = len(test_cases)
    return passed_cnt, total - passed_cnt, first_err


def verify_generated_problem(item: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    buggy_code = strip_spoilers(str(item.get("buggy_code") or ""))
    fixed_code = strip_spoilers(str(item.get("fixed_code") or ""))
    test_cases = item.get("test_cases") or []

    if not isinstance(test_cases, list) or not (4 <= len(test_cases) <= 6):
        return False, {
            "reason": f"Expected 4-6 test cases, got {len(test_cases) if isinstance(test_cases, list) else type(test_cases)}"
        }

    line_cnt = len(buggy_code.strip().splitlines())
    if not (45 <= line_cnt <= 165):
        return False, {"reason": f"buggy_code line count {line_cnt} outside 45-165 range"}

    patch_check = runner.validate_minimal_patch(buggy_code, fixed_code, language="python")
    if not patch_check.get("valid"):
        return False, {
            "reason": f"validate_minimal_patch failed: {patch_check.get('message')}",
            "patch_valid": False,
        }

    changed_lines = int(patch_check.get("changed_lines") or 0)
    if not (1 <= changed_lines <= 12):
        return False, {
            "reason": f"Patch changed {changed_lines} lines (must be 1-12)",
            "patch_valid": False,
        }

    t0 = time.monotonic()
    fixed_batch = runner.evaluate_patch(
        user_code=fixed_code,
        test_cases=test_cases,
        language="python",
        starter_code=buggy_code,
    )
    fixed_elapsed = time.monotonic() - t0
    if not fixed_batch.get("passed"):
        actual_details = []
        for idx_tc, tc in enumerate(test_cases, 1):
            rc = runner.run_custom_code(fixed_code, str(tc.get("input", "")), language="python")
            if rc.get("success"):
                actual_details.append(
                    f"TC{idx_tc} fixed_stdout={rc.get('output', '').strip()!r} (expected={str(tc.get('expected_output', '')).strip()!r})"
                )
            else:
                actual_details.append(f"TC{idx_tc} err={rc.get('error', '')!r}")
        return False, {
            "reason": f"fixed_code failed: {fixed_batch.get('message')}\nPer-test runs: {'; '.join(actual_details)}",
            "patch_valid": True,
            "fixed_str": "FAIL",
        }

    if fixed_elapsed >= 8.0:
        return False, {
            "reason": f"fixed_code took {fixed_elapsed:.2f}s (>= 8.0s limit)",
            "patch_valid": True,
        }

    t1 = time.monotonic()
    buggy_batch = runner.evaluate_patch(
        user_code=buggy_code,
        test_cases=test_cases,
        language="python",
    )
    buggy_elapsed = time.monotonic() - t1
    if buggy_batch.get("passed"):
        return False, {
            "reason": "buggy_code unexpectedly passed all test cases",
            "patch_valid": True,
            "fixed_str": f"{len(test_cases)}/{len(test_cases)} passed",
            "buggy_str": f"0/{len(test_cases)} failed",
        }

    _, buggy_failed, _ = count_per_test_results(buggy_code, test_cases)
    total = len(test_cases)
    if buggy_failed < 1:
        return False, {"reason": "buggy_code failed 0 individual test cases", "patch_valid": True}

    return True, {
        "buggy_code": buggy_code,
        "fixed_code": fixed_code,
        "test_cases": test_cases,
        "patch_valid": True,
        "buggy_str": f"{buggy_failed}/{total} failed",
        "fixed_str": f"{total}/{total} passed",
        "elapsed": max(fixed_elapsed, buggy_elapsed),
    }


def load_staged_bugs() -> List[Dict[str, Any]]:
    if not OUTPUT_PATH.exists():
        return []
    try:
        data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def load_or_seed_processed(existing_staged: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    state: Dict[str, Dict[str, Any]] = {}
    if PROCESSED_PATH.exists():
        try:
            raw = json.loads(PROCESSED_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state = raw
        except Exception:
            state = {}

    changed = False
    for sid, status in SEEDED_FIRST_RUN.items():
        if sid not in state:
            state[sid] = {"status": status, "seeded": True}
            changed = True
    for item in existing_staged:
        sid = str(item.get("source_instance_id") or "").strip()
        if sid and sid not in state:
            state[sid] = {"status": "VERIFIED", "title": item.get("title", "")}
            changed = True

    if changed or not PROCESSED_PATH.exists():
        PROCESSED_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return state


def save_staged_and_state(staged: List[Dict[str, Any]], processed: Dict[str, Dict[str, Any]]) -> None:
    OUTPUT_PATH.write_text(json.dumps(staged, indent=2, ensure_ascii=False), encoding="utf-8")
    PROCESSED_PATH.write_text(json.dumps(processed, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Resumable synthesize, verify & import SWE-bench Real World bugs.")
    parser.add_argument(
        "--target-total",
        type=int,
        default=200,
        help="Stop once real_world_problems.db reaches this total row count (default: 200).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional max candidates to attempt in this run (0 = unlimited until --target-total).",
    )
    args = parser.parse_args()
    target_total = max(1, int(args.target_total))
    run_limit = max(0, int(args.limit))

    if not CANDIDATES_PATH.exists():
        raise FileNotFoundError(f"Missing {CANDIDATES_PATH}")
    if not REAL_WORLD_DB_PATH.exists():
        raise FileNotFoundError(f"Missing {REAL_WORLD_DB_PATH}")

    candidates_list = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
    staged = load_staged_bugs()
    processed = load_or_seed_processed(staged)

    conn = sqlite3.connect(str(REAL_WORLD_DB_PATH), timeout=10.0)
    try:
        backfilled_existing = sync_staged_into_db(conn, staged)
        db_total, sector_counts, diff_counts, db_titles = get_db_stats(conn)

        seen_ids: Set[str] = {str(x.get("source_instance_id") or "").strip() for x in staged}
        seen_titles: Set[str] = {
            str(x.get("title") or "").strip().lower() for x in staged if str(x.get("title") or "").strip()
        } | db_titles

        pending = [c for c in candidates_list if c.get("instance_id") not in processed]
        if run_limit > 0:
            pending = pending[:run_limit]

        print("=== SWE-bench Real World Pipeline Pre-Flight ===", flush=True)
        print(f"DB rows right now:      {db_total} (synced {backfilled_existing} already-staged)", flush=True)
        print(f"Target total rows:      {target_total}", flush=True)
        print(f"Unprocessed candidates: {len(pending)}", flush=True)
        print(f"Sector distribution:    {sector_counts}", flush=True)
        print(f"Difficulty breakdown:   {diff_counts}", flush=True)
        print("=================================================", flush=True)

        if db_total >= target_total:
            print(f"Target total {target_total} already reached ({db_total} rows). Nothing to do.", flush=True)
            return 0

        if not pending:
            print("No unprocessed candidates left in swebench_candidates.json.", flush=True)
            return 0

        client = load_gemini_client()
        exhausted_models: Set[str] = set()
        verified_count = 0
        rejected_count = 0

        for idx, cand in enumerate(pending, 1):
            time.sleep(1.0)
            db_total, sector_counts, diff_counts, db_titles = get_db_stats(conn)
            seen_titles |= db_titles
            if db_total >= target_total:
                print(f"Reached target total {target_total} rows in DB! Stopping cleanly.", flush=True)
                break

            instance_id = str(cand["instance_id"])
            print(
                f"[{idx}/{len(pending)} | DB {db_total}/{target_total}] Synthesizing {instance_id} ({cand.get('repo', '')})...",
                flush=True,
            )
            sector_hint, diff_hint = build_balance_guidance(sector_counts, diff_counts)

            retry_feedback: Optional[str] = None
            verified_record: Optional[Dict[str, Any]] = None
            last_meta: Dict[str, Any] = {}
            last_title = "-"
            last_sector = "-"
            last_diff = "-"
            aborted_for_quota = False

            for attempt in range(4):
                try:
                    raw_obj = call_gemini_generate(
                        client,
                        build_prompt(cand, sector_hint, diff_hint, retry_feedback=retry_feedback),
                        exhausted_models,
                    )
                    last_title = str(raw_obj.get("title") or "-").strip()
                    last_sector = normalize_sector(str(raw_obj.get("sector") or ""))
                    last_diff = normalize_difficulty(str(raw_obj.get("difficulty") or ""))
                    if last_title.lower() in seen_titles or not last_title or last_title == "-":
                        retry_feedback = (
                            f"Title '{last_title}' already exists or is empty. Pick a distinct Title Case incident title."
                        )
                        print(f"  Attempt {attempt + 1} duplicate/empty title: {last_title}", flush=True)
                        continue

                    ok, meta = verify_generated_problem(raw_obj)
                    last_meta = meta
                    if ok:
                        verified_record = {
                            "source_instance_id": instance_id,
                            "title": last_title,
                            "difficulty": last_diff,
                            "category": last_sector,
                            "sector": last_sector,
                            "bug_category": str(raw_obj.get("bug_category") or "Logic Bug").strip(),
                            "tags": json.dumps([str(t).strip().lower() for t in (raw_obj.get("tags") or [])[:5]]),
                            "description": str(raw_obj.get("description") or "").strip(),
                            "buggy_code": meta["buggy_code"],
                            "fixed_code": meta["fixed_code"],
                            "hint": str(raw_obj.get("hint") or "").strip(),
                            "root_cause": str(raw_obj.get("root_cause") or "").strip(),
                            "followup_question": str(raw_obj.get("followup_question") or "").strip(),
                            "test_cases": json.dumps(meta["test_cases"]),
                            "language": "python",
                        }
                        break
                    retry_feedback = str(meta.get("reason") or "Verification failed")
                    print(f"  Attempt {attempt + 1} failed: {retry_feedback[:140]}", flush=True)
                except GeminiQuotaOrOutageError as qerr:
                    print(f"  [STOPPING] {qerr} (candidate NOT marked rejected; safe to resume later)", flush=True)
                    aborted_for_quota = True
                    break
                except Exception as exc:
                    retry_feedback = str(exc)
                    last_meta = {"reason": retry_feedback}
                    print(f"  Attempt {attempt + 1} errored: {retry_feedback[:140]}", flush=True)

            if aborted_for_quota:
                break

            if verified_record is not None:
                inserted = False
                if instance_id not in seen_ids and last_title.lower() not in seen_titles:
                    staged.append(verified_record)
                    seen_ids.add(instance_id)
                    seen_titles.add(last_title.lower())
                    inserted = insert_problem_into_db(conn, verified_record)
                verified_count += 1
                processed[instance_id] = {
                    "status": "VERIFIED",
                    "title": verified_record["title"],
                    "sector": verified_record["sector"],
                    "difficulty": verified_record["difficulty"],
                }
                save_staged_and_state(staged, processed)
                db_total_now, _, _, _ = get_db_stats(conn)
                print(
                    f"  -> VERIFIED & {'IMPORTED' if inserted else 'STAGED'}: "
                    f"{verified_record['title']} [{verified_record['sector']} / {verified_record['difficulty']}] "
                    f"(DB total: {db_total_now}/{target_total})",
                    flush=True,
                )
                if db_total_now >= target_total:
                    print(f"Target total {target_total} reached! Stopping cleanly.", flush=True)
                    break
            else:
                rejected_count += 1
                reason_str = str(last_meta.get("reason") or "unknown").replace("\n", " ")[:120]
                processed[instance_id] = {
                    "status": "REJECTED",
                    "reason": reason_str,
                }
                save_staged_and_state(staged, processed)
                print(f"  -> REJECTED: {reason_str}", flush=True)

        final_total, final_sectors, final_diffs, _ = get_db_stats(conn)
        print("\n=== Pipeline Run Summary ===", flush=True)
        print(f"Session verified:       {verified_count}", flush=True)
        print(f"Session rejected:       {rejected_count}", flush=True)
        print(f"Final DB total rows:    {final_total}", flush=True)
        print(f"Sector distribution:    {final_sectors}", flush=True)
        print(f"Difficulty breakdown:   {final_diffs}", flush=True)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
