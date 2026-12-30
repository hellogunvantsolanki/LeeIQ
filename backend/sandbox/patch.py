import ast
from collections import Counter
import difflib
import io
import math
import tokenize
from typing import Any, Dict, List, Optional, Tuple

from sandbox.config import normalize_language_key


def _scan_python_comment_cols(lines: List[str]) -> Dict[int, int]:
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


def strip_python_comments(code: str) -> str:
    """Safely strip Python # comments via tokenize (with lexer fallback) preserving string literals."""
    if not isinstance(code, str) or not code.strip():
        return code or ""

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
        for row, col in _scan_python_comment_cols(lines).items():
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

    cleaned_lines: List[str] = []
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


def strip_c_style_comments(code: str) -> str:
    """Safely strips // and /* */ comments while preserving quotes and template/raw strings."""
    if not isinstance(code, str) or not code.strip():
        return code or ""

    working = code.replace("\r\n", "\n")
    out: List[str] = []
    i = 0
    n = len(working)
    state: Optional[str] = None  # '"', "'", "`", "line", "block"

    while i < n:
        ch = working[i]
        nxt = working[i + 1] if i + 1 < n else ""

        if state == "line":
            if ch == "\n":
                state = None
                out.append("\n")
            i += 1
            continue

        if state == "block":
            if ch == "*" and nxt == "/":
                state = None
                i += 2
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue

        if state in ('"', "'", "`"):
            out.append(ch)
            if ch == "\\" and i + 1 < n and state != "`":
                out.append(nxt)
                i += 2
                continue
            if ch == "\\" and state == "`" and nxt in ("\\", "`", "$"):
                out.append(nxt)
                i += 2
                continue
            if ch == state:
                state = None
            i += 1
            continue

        if ch == "/" and nxt == "/":
            state = "line"
            i += 2
            continue
        if ch == "/" and nxt == "*":
            state = "block"
            i += 2
            continue
        if ch in ('"', "'", "`"):
            state = ch
            out.append(ch)
            i += 1
            continue

        out.append(ch)
        i += 1

    cleaned_lines: List[str] = []
    for raw_line in "".join(out).split("\n"):
        trimmed = raw_line.rstrip()
        if not trimmed and (not cleaned_lines or cleaned_lines[-1] == ""):
            continue
        cleaned_lines.append(trimmed)

    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()

    result = "\n".join(cleaned_lines)
    if working.endswith("\n") and result:
        result += "\n"
    return result


def strip_language_comments(code: str, language: str = "python") -> str:
    """Strips spoiler comments according to language while preserving string literals."""
    norm = normalize_language_key(language)
    if norm == "python":
        return strip_python_comments(code)
    if norm in ("java", "cpp", "javascript", "typescript", "go"):
        return strip_c_style_comments(code)
    return code or ""


def _normalize_lines(code: str) -> List[str]:
    lines = [line.rstrip() for line in (code or "").replace("\r\n", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _normalize_code_for_patch_check(code: str, language: str = "python") -> List[str]:
    """Strip comments for the given language and return non-empty lines with trailing whitespace removed."""
    comment_free = strip_language_comments(code or "", language=language)
    normalized: List[str] = []
    for raw_line in comment_free.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        trimmed = raw_line.rstrip()
        if not trimmed.strip():
            continue
        normalized.append(trimmed)
    return normalized


def validate_minimal_patch(
    original_code: str,
    submitted_code: str,
    language: str = "python",
) -> Dict[str, Any]:
    """
    Enforce LeeIQ's 'Debug & Patch, Don't Rewrite' rule across all supported languages.
    Rejects full rewrites when changed lines strictly exceed the comment-stripped line diff budget,
    and (for Python) verifies preservation of top-level starter function definitions.
    """
    norm_lang = normalize_language_key(language)
    orig_lines = _normalize_code_for_patch_check(original_code, language=norm_lang)
    sub_lines = _normalize_code_for_patch_check(submitted_code, language=norm_lang)

    if not orig_lines:
        return {
            "valid": True,
            "changed_lines": 0,
            "max_allowed_changes": 3,
            "similarity": 1.0,
            "reason": None,
            "message": "",
        }

    changed_lines = 0
    matcher = difflib.SequenceMatcher(None, orig_lines, sub_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            changed_lines += max(i2 - i1, j2 - j1)
        elif tag == "delete":
            changed_lines += i2 - i1
        elif tag == "insert":
            changed_lines += j2 - j1

    max_allowed_changes = max(3, math.ceil(len(orig_lines) * 0.40))
    norm_orig = "\n".join(orig_lines)
    norm_sub = "\n".join(sub_lines)
    similarity = round(difflib.SequenceMatcher(None, norm_orig, norm_sub).ratio(), 4)

    if not sub_lines or changed_lines > max_allowed_changes:
        return {
            "valid": False,
            "changed_lines": changed_lines,
            "max_allowed_changes": max_allowed_changes,
            "similarity": similarity,
            "reason": "rewrite_detected",
            "message": (
                f"Rewrite detected ({changed_lines} lines changed, max {max_allowed_changes} allowed). "
                "LeeIQ requires patching the existing buggy code rather than rewriting from scratch."
            ),
        }

    if (language or "python").strip().lower() in ("python", "python3"):
        try:
            orig_tree = ast.parse(original_code or "")
            orig_top_funcs = [
                node.name
                for node in orig_tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
        except SyntaxError:
            orig_top_funcs = []

        if orig_top_funcs:
            try:
                sub_tree = ast.parse(submitted_code or "")
                sub_top_funcs = {
                    node.name
                    for node in sub_tree.body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                }
                missing = [fn for fn in orig_top_funcs if fn not in sub_top_funcs]
                if missing:
                    return {
                        "valid": False,
                        "changed_lines": changed_lines,
                        "max_allowed_changes": max_allowed_changes,
                        "similarity": similarity,
                        "reason": "rewrite_detected",
                        "message": (
                            f"Rewrite detected (missing starter function {', '.join(missing)}; "
                            f"{changed_lines} lines changed, max {max_allowed_changes} allowed). "
                            "LeeIQ requires patching the existing buggy code rather than rewriting from scratch."
                        ),
                    }
            except SyntaxError:
                pass

    return {
        "valid": True,
        "changed_lines": changed_lines,
        "max_allowed_changes": max_allowed_changes,
        "similarity": similarity,
        "reason": None,
        "message": "",
    }


def _ast_node_counter(code: str) -> Optional[Counter]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None

    counts: Counter = Counter()
    for node in ast.walk(tree):
        node_type = type(node).__name__
        if isinstance(node, ast.Name):
            sig: Tuple[Any, ...] = (node_type, node.id)
        elif isinstance(node, ast.Attribute):
            sig = (node_type, node.attr)
        elif isinstance(node, ast.Constant):
            sig = (node_type, repr(node.value))
        else:
            sig = (node_type,)
        counts[sig] += 1
    return counts


def compute_patch_metrics(
    starter_code: str,
    user_code: str,
    language: str = "python",
    runtime_ms: int = 0,
) -> Dict[str, Any]:
    starter_lines = _normalize_lines(starter_code)
    user_lines = _normalize_lines(user_code)

    raw_diff = list(difflib.unified_diff(starter_lines, user_lines, n=0))

    lines_added = 0
    lines_removed = 0
    diff_lines: List[str] = []

    for line in raw_diff:
        if line.startswith(("---", "+++", "@@")):
            continue
        if line.startswith("+"):
            lines_added += 1
            if len(diff_lines) < 20:
                diff_lines.append(line)
        elif line.startswith("-"):
            lines_removed += 1
            if len(diff_lines) < 20:
                diff_lines.append(line)

    lines_changed = max(lines_added, lines_removed)

    ast_delta: Optional[int] = None
    if (language or "python").lower().strip() in ("python", "python3"):
        starter_ast = _ast_node_counter(starter_code)
        user_ast = _ast_node_counter(user_code)
        if starter_ast is not None and user_ast is not None:
            ast_delta = (
                sum((starter_ast - user_ast).values())
                + sum((user_ast - starter_ast).values())
            )

    if lines_changed <= 2 and (ast_delta is None or ast_delta <= 6):
        grade = "Surgical"
        multiplier = 1.5
    elif lines_changed <= 5 and (ast_delta is None or ast_delta <= 14):
        grade = "Clean"
        multiplier = 1.2
    else:
        grade = "Refactor"
        multiplier = 1.0

    return {
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "lines_changed": lines_changed,
        "ast_delta": ast_delta if ast_delta is not None else 0,
        "grade": grade,
        "multiplier": multiplier,
        "runtime_ms": max(1, int(runtime_ms)),
        "diff_lines": diff_lines,
    }
