"""Fetch and filter surgical single-file Python bug candidates from SWE-bench Verified."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

DATASET_ROWS_URL = "https://datasets-server.huggingface.co/rows"
DATASET_NAME = "princeton-nlp/SWE-bench_Verified"
OUTPUT_PATH = Path(__file__).resolve().parent / "swebench_candidates.json"
EXCLUDED_REPOS = frozenset({"sympy/sympy", "matplotlib/matplotlib"})

_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|testing)/|(?:^|/)test_[^/]+\.py$|(?:^|/)[^/]+_test\.py$|(?:^|/)conftest\.py$",
    re.IGNORECASE,
)

_COUPLED_PENALTY_RE = re.compile(
    r"(?:migrations|makemigrations|migrate|migrationwriter|templates?|templatetags|"
    r"\.pyx\b|\.pxd\b|\bcdef\b|cython|c_ext|ext_modules|setup\.py|setuptools|"
    r"sphinx/ext|docutils|admin\.py|wsgi|asgi)",
    re.IGNORECASE,
)

_PURE_LOGIC_BOOST_RE = re.compile(
    r"\b(?:parse|parser|parsing|regex|token|format|serialize|json|url|path|"
    r"validate|validator|validation|boundary|edge\s*case|off-by-one|overflow|"
    r"clamp|round|precision|interval|range|slice|index|sort|merge|cache|state|"
    r"retry|timeout|backoff|hash|escape|unescape|encode|decode|quote|split|strip|"
    r"simplify|solve|eval|matrix|polynomial|expression|datetime|timezone|utc|iso)\b",
    re.IGNORECASE,
)


def extract_patched_files(patch: str) -> List[str]:
    """Return ordered unique file paths modified in a unified git diff."""
    files: List[str] = []
    seen = set()
    for line in (patch or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                b_path = parts[3]
                if b_path.startswith("b/"):
                    b_path = b_path[2:]
                if b_path not in seen:
                    seen.add(b_path)
                    files.append(b_path)
    if files:
        return files

    for line in (patch or "").splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip().split("\t")[0]
            if path == "/dev/null":
                continue
            if path.startswith("b/"):
                path = path[2:]
            if path not in seen:
                seen.add(path)
                files.append(path)
    return files


def count_surgical_changed_lines(patch: str) -> Tuple[int, int]:
    """Count non-blank, non-comment added/removed code lines and diff hunks."""
    changed = 0
    hunks = 0
    in_hunk = False
    for line in (patch or "").splitlines():
        if line.startswith("diff --git ") or line.startswith("--- ") or line.startswith("+++ "):
            in_hunk = False
            continue
        if line.startswith("@@ "):
            hunks += 1
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            code = line[1:].strip()
            if not code or code.startswith("#"):
                continue
            changed += 1
    return changed, hunks


def is_non_test_python_file(path: str) -> bool:
    """Return True if path points to a non-test Python source file."""
    norm = (path or "").replace("\\", "/").strip()
    if not norm.endswith(".py"):
        return False
    return not bool(_TEST_PATH_RE.search(norm))


def summarize_problem_statement(problem_statement: str, max_len: int = 88) -> str:
    """Extract a clean single-line summary from a SWE-bench problem statement."""
    for raw_line in (problem_statement or "").splitlines():
        cleaned = re.sub(r"[`*_#>]+", "", raw_line).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) >= 16:
            return cleaned[: max_len - 1] + "…" if len(cleaned) > max_len else cleaned
    fallback = re.sub(r"\s+", " ", (problem_statement or "")).strip()
    return fallback[: max_len - 1] + "…" if len(fallback) > max_len else fallback


def score_candidate(row: Dict[str, Any], filepath: str, changed_lines: int, hunks: int) -> float:
    """Rank surgical candidates so pure-logic self-contained bugs float to the top."""
    repo = str(row.get("repo") or "")
    stmt = str(row.get("problem_statement") or "")
    patch = str(row.get("patch") or "")
    combined = f"{repo}\n{filepath}\n{stmt[:2000]}\n{patch}"

    score = 100.0
    # Prefer very tight surgical diffs (1-4 lines, single hunk)
    score -= abs(changed_lines - 2.5) * 3.0
    if hunks == 1:
        score += 12.0
    else:
        score -= (hunks - 1) * 8.0

    # Reward pure logic / parsing / math / state / edge-case indicators
    logic_hits = len(set(m.lower() for m in _PURE_LOGIC_BOOST_RE.findall(combined)))
    score += min(logic_hits, 8) * 4.5

    # Penalize framework/migration/template/C-extension coupling
    penalty_hits = len(_COUPLED_PENALTY_RE.findall(combined))
    score -= penalty_hits * 18.0

    if "django/db/migrations" in filepath or "django/template" in filepath:
        score -= 35.0
    if not str(row.get("test_patch") or "").strip():
        score -= 40.0

    # Mild preference for readable problem statements neither empty nor multi-page dumps
    stmt_len = len(stmt)
    if 120 <= stmt_len <= 2500:
        score += 6.0
    elif stmt_len > 6000:
        score -= 6.0

    return score


def fetch_all_swebench_rows(total_rows: int = 500, page_size: int = 100) -> List[Dict[str, Any]]:
    """Fetch all rows from Hugging Face Datasets Server in 100-row pages."""
    rows: List[Dict[str, Any]] = []
    timeout = httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        for offset in range(0, total_rows, page_size):
            params = {
                "dataset": DATASET_NAME,
                "config": "default",
                "split": "test",
                "offset": offset,
                "length": page_size,
            }
            last_exc: Optional[Exception] = None
            for attempt in range(3):
                try:
                    resp = client.get(DATASET_ROWS_URL, params=params)
                    resp.raise_for_status()
                    payload = resp.json()
                    page_items = payload.get("rows") or []
                    for item in page_items:
                        if isinstance(item, dict) and isinstance(item.get("row"), dict):
                            rows.append(item["row"])
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    time.sleep(1.5 * (attempt + 1))
            if last_exc is not None:
                raise RuntimeError(f"Failed fetching offset={offset}: {last_exc}") from last_exc
    return rows


def select_top_candidates(rows: List[Dict[str, Any]], limit: Optional[int] = None) -> Tuple[List[Dict[str, Any]], int]:
    """Filter surgical single-file Python bugs and return all matching ranked candidates."""
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for row in rows:
        repo = str(row.get("repo") or "").strip().lower()
        if repo in EXCLUDED_REPOS:
            continue
        patch = str(row.get("patch") or "")
        files = extract_patched_files(patch)
        if len(files) != 1:
            continue
        filepath = files[0]
        if not is_non_test_python_file(filepath):
            continue
        changed_lines, hunks = count_surgical_changed_lines(patch)
        if not (1 <= changed_lines <= 12):
            continue

        rank_score = score_candidate(row, filepath, changed_lines, hunks)
        candidate = {
            "instance_id": str(row.get("instance_id") or ""),
            "repo": str(row.get("repo") or ""),
            "problem_statement": str(row.get("problem_statement") or ""),
            "patch": patch,
            "test_patch": str(row.get("test_patch") or ""),
            "changed_lines_count": changed_lines,
        }
        scored.append((rank_score, candidate))

    scored.sort(key=lambda pair: (-pair[0], pair[1]["changed_lines_count"], pair[1]["instance_id"]))
    selected = [c for _, c in scored] if limit is None else [c for _, c in scored[:limit]]
    return selected, len(scored)


def main() -> None:
    rows = fetch_all_swebench_rows(total_rows=500, page_size=100)
    top_candidates, total_matched = select_top_candidates(rows, limit=None)

    os.makedirs(OUTPUT_PATH.parent, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(top_candidates, fh, indent=2, ensure_ascii=False)

    print(
        f"Fetched {len(rows)} rows; {total_matched} matched surgical filter "
        f"(1 non-test .py file, 1-12 changed lines, excluding sympy/matplotlib). "
        f"Saved all {len(top_candidates)} candidates to {OUTPUT_PATH}."
    )
    print("\n#  | instance_id | repo | changed_lines_count | summary")
    print("---|-------------|------|---------------------|--------")
    for idx, item in enumerate(top_candidates, 1):
        summary = summarize_problem_statement(item["problem_statement"])
        print(
            f"{idx:2d} | {item['instance_id']} | {item['repo']} | "
            f"{item['changed_lines_count']} | {summary}"
        )


if __name__ == "__main__":
    main()
