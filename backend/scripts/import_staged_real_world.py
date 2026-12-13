"""Idempotently import verified staged Real World bugs into backend/real_world_problems.db."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
STAGED_PATH = SCRIPT_DIR / "staged_real_world_bugs.json"
DB_PATH = BACKEND_DIR / "real_world_problems.db"


def ensure_json_str(value: object) -> str:
    if isinstance(value, str):
        parsed = json.loads(value)
        return json.dumps(parsed)
    return json.dumps(value)


def main() -> None:
    if not STAGED_PATH.exists():
        raise FileNotFoundError(f"Missing {STAGED_PATH}")
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Missing {DB_PATH}")

    staged = json.loads(STAGED_PATH.read_text(encoding="utf-8"))
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)

    inserted = 0
    skipped = 0
    for item in staged:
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
        if cur.rowcount > 0:
            inserted += 1
        else:
            skipped += 1

    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM problems").fetchone()[0]
    diffs = conn.execute(
        "SELECT difficulty, COUNT(*) FROM problems GROUP BY difficulty ORDER BY difficulty"
    ).fetchall()
    rows = conn.execute(
        "SELECT id, title, difficulty, sector FROM problems ORDER BY id"
    ).fetchall()
    conn.close()

    print(f"Imported: {inserted}, Skipped (already present): {skipped}, Total rows: {total}")
    print("Difficulty breakdown:", diffs)
    print("\nid | title | difficulty | sector")
    print("---|-------|------------|-------")
    for r in rows:
        print(f"{r[0]} | {r[1]} | {r[2]} | {r[3]}")


if __name__ == "__main__":
    main()
