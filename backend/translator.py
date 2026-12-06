import asyncio
import atexit
import json
import logging
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

import httpx
from ai_generator import _call_gemini_api as _DEFAULT_CALL_GEMINI_API, _load_env_key
from database import (
    ensure_language_variants_db,
    fetch_sqlite_problem_translation,
    fetch_supabase_problem_translation,
    normalize_mode,
    save_sqlite_problem_translation,
    save_supabase_problem_translation,
)
from runner import (
    _resolve_language_config,
    capture_service_exception,
    normalize_language_key,
    strip_language_comments,
)

# Keep module-level _call_gemini_api hook so tests can monkeypatch translator._call_gemini_api
_call_gemini_api = _DEFAULT_CALL_GEMINI_API

# Fast non-preview Flash-Lite / Flash models first; slow preview model demoted to final fallback
TRANSLATION_MODELS: Tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-flash-latest",
    "gemini-3-flash-preview",
)

TRANSLATION_TIMEOUT_SEC = 15.0
_TRANSLATION_HTTP = httpx.Client(
    timeout=httpx.Timeout(connect=4.0, read=TRANSLATION_TIMEOUT_SEC, write=4.0, pool=5.0),
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=30.0),
)
atexit.register(_TRANSLATION_HTTP.close)

# Ensure SQLite translation cache runs in WAL mode with busy_timeout=10000
try:
    ensure_language_variants_db()
except Exception:
    pass

logger = logging.getLogger(__name__)

# Tier 1: Permanent in-process translation cache keyed by (mode, problem_id, canonical_lang)
_MEM_CACHE_LOCK = threading.Lock()
_MEM_TRANSLATION_CACHE: Dict[Tuple[str, int, str], str] = {}

# Deduplication locks so concurrent requests for the same key only trigger one LLM translation
_SYNC_KEY_LOCKS_GUARD = threading.Lock()
_SYNC_KEY_LOCKS: Dict[Tuple[str, int, str], threading.Lock] = {}

_ASYNC_KEY_LOCKS_GUARD = threading.Lock()
_ASYNC_KEY_LOCKS: Dict[Tuple[Any, str, int, str], asyncio.Lock] = {}

_LANGUAGE_GUIDANCE: Dict[str, Tuple[str, str]] = {
    "java": (
        "Java 21",
        "Produce ONE single self-contained file with `public class Solution` and `public static void main(String[] args)`. "
        "Import only needed standard classes (`java.util.*`, `java.io.*`). Never place a package declaration. "
        "Use clean `camelCase` variable and method names (never `snake_case` with `_`), and keep stdin reading simple without unnecessary temp variables.",
    ),
    "cpp": (
        "C++20",
        "Produce ONE single self-contained C++20 file starting with `#include <bits/stdc++.h>` followed by `using namespace std;`, "
        "clean `camelCase` helper function(s) and variables (never `snake_case` with `_`), and `int main()`. "
        "Read stdin cleanly (`cin >> n;` or `if (getline(cin, line) && !line.empty())`), avoid `stoi` or temporary `nStr` variables, "
        "write exact stdout via `cout`, and never prefix identifiers with `std::`.",
    ),
    "javascript": (
        "JavaScript (Node.js 24)",
        "Produce ONE single runnable Node.js file reading stdin via `const fs = require('fs'); fs.readFileSync(0, 'utf8')` "
        "(or splitting lines) and writing exact stdout via `console.log` / `process.stdout.write`. "
        "Use clean `camelCase` variable and function names (never `snake_case` with `_`), and keep code simple without unnecessary temp variables.",
    ),
    "typescript": (
        "TypeScript (Node.js native strip-types compatible)",
        "Produce ONE single runnable TypeScript file with clean explicit types (e.g. `number`, `string`, `boolean`, `number[]`). "
        "Use `import * as fs from 'fs';` with `fs.readFileSync(0, 'utf8')`. Avoid TypeScript `enum`, `namespace`, or parameter properties "
        "so Node `--experimental-strip-types` executes it directly cleanly. "
        "Use clean `camelCase` variable and function names (never `snake_case` with `_`), and keep code simple without unnecessary temp variables.",
    ),
    "go": (
        "Go 1.22",
        "Produce ONE single runnable Go file starting with `package main` and defining `func main()`. "
        "Only import packages actually used (e.g. `fmt`, `os`, `bufio`, `strings`, `strconv`) so `go build` never fails on unused imports. "
        "Use clean `camelCase` variable and function names (never `snake_case` with `_`), and keep code simple.",
    ),
}

_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_+-]*\s*\n?(.*?)\n?```\s*$", re.DOTALL)


def _get_sync_key_lock(cache_key: Tuple[str, int, str]) -> threading.Lock:
    with _SYNC_KEY_LOCKS_GUARD:
        lock = _SYNC_KEY_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _SYNC_KEY_LOCKS[cache_key] = lock
        return lock


def _get_async_key_lock(cache_key: Tuple[str, int, str]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    full_key = (id(loop), cache_key[0], cache_key[1], cache_key[2])
    with _ASYNC_KEY_LOCKS_GUARD:
        lock = _ASYNC_KEY_LOCKS.get(full_key)
        if lock is None:
            lock = asyncio.Lock()
            _ASYNC_KEY_LOCKS[full_key] = lock
        return lock


_CPP_STRING_OR_STD_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\bstd::')
_CPP_TMP_STOI_RE = re.compile(
    r"^([ \t]*)string\s+([A-Za-z_]\w*)\s*;\s*\n"
    r"[ \t]*(?:if\s*\(\s*!\s*\(\s*cin\s*>>\s*\2\s*\)\s*\)\s*return\s+0\s*;|"
    r"cin\s*>>\s*\2\s*;|"
    r"if\s*\(\s*!\s*getline\s*\(\s*cin\s*,\s*\2\s*\)\s*\)\s*return\s+0\s*;|"
    r"getline\s*\(\s*cin\s*,\s*\2\s*\)\s*;)\s*\n"
    r"[ \t]*(int|long\s+long|long|double|float)\s+([A-Za-z_]\w*)\s*=\s*(?:sto(?:i|ll|l|d|f)|toInt)\(\s*\2\s*\)\s*;",
    flags=re.MULTILINE,
)


def _simplify_cpp_temp_stoi(code: str) -> str:
    """Replaces `string tmp; cin >> tmp; int n = stoi(tmp);` with `int n; cin >> n;` when `tmp` is unused elsewhere."""
    def _repl(match: re.Match) -> str:
        indent, tmp_var, num_type, target_var = match.groups()
        # Ensure tmp_var is only used in the matched block (declaration + read + stoi)
        outside = code[:match.start()] + code[match.end():]
        if re.search(rf"\b{re.escape(tmp_var)}\b", outside):
            return match.group(0)
        return f"{indent}{num_type} {target_var};\n{indent}cin >> {target_var};"

    return _CPP_TMP_STOI_RE.sub(_repl, code)


_CPP_STD_UNDERSCORE_IDS = {
    "unordered_map", "unordered_set", "unordered_multimap", "unordered_multiset",
    "priority_queue", "make_pair", "make_tuple", "make_shared", "make_unique",
    "push_back", "pop_back", "emplace_back", "push_front", "pop_front", "emplace_front",
    "lower_bound", "upper_bound", "equal_range", "binary_search",
    "next_permutation", "prev_permutation", "max_element", "min_element", "minmax_element",
    "is_sorted", "to_string", "c_str", "find_first_of", "find_first_not_of",
    "find_last_of", "find_last_not_of", "size_t", "ssize_t", "ptrdiff_t", "nullptr_t",
    "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t", "uint64_t",
    "numeric_limits", "ios_base", "sync_with_stdio", "is_same", "stable_sort",
    "partial_sort", "nth_element", "inplace_merge", "set_intersection", "set_union",
    "set_difference", "copy_if", "remove_if", "count_if", "find_if", "all_of", "any_of",
    "none_of", "for_each", "inner_product", "partial_sum", "adjacent_difference",
    "string_view", "is_permutation", "lexicographical_compare", "reverse_copy",
    "unique_copy", "rotate_copy", "fill_n", "generate_n", "iota",
}
_PYTHON_STD_UNDERSCORE_IDS = {
    "bisect_left", "bisect_right", "insort_left", "insort_right",
    "lru_cache", "cmp_to_key", "total_ordering", "singledispatch",
    "move_to_end", "most_common", "default_factory",
    "ascii_lowercase", "ascii_uppercase", "ascii_letters",
    "zip_longest", "from_iterable", "combinations_with_replacement",
    "is_integer", "as_integer_ratio", "bit_length", "bit_count",
    "to_bytes", "from_bytes", "is_alive", "is_set", "is_dataclass",
    "make_dataclass", "max_unicode",
}

_SNAKE_TOKEN_RE = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`|^\s*#[^\n]*|\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b',
    flags=re.MULTILINE,
)


def _snake_to_camel(code: str, canonical_lang: str = "cpp") -> str:
    """Converts user-defined snake_case identifiers to camelCase, preserving strings, headers, and stdlib names."""
    if not code:
        return code
    std_ids = _CPP_STD_UNDERSCORE_IDS if canonical_lang == "cpp" else (
        _PYTHON_STD_UNDERSCORE_IDS if canonical_lang == "python" else set()
    )

    def _repl(match: re.Match) -> str:
        ident = match.group(1)
        if not ident or ident in std_ids:
            return match.group(0)
        parts = ident.split("_")
        return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:] if p)

    return _SNAKE_TOKEN_RE.sub(_repl, code)


def _snake_to_camel_cpp(code: str) -> str:
    """Converts user-defined snake_case identifiers in C++ to camelCase, preserving strings, headers, and STL names."""
    return _snake_to_camel(code, "cpp")


def _pick_unused_loop_var(code: str) -> str:
    for candidate in ("i", "j", "k", "idx", "step", "cnt"):
        if not re.search(rf"\b{candidate}\b", code):
            return candidate
    return "idx"


def _simplify_loop_underscores(code: str, canonical_lang: str) -> str:
    """Replaces throwaway `for _ in range(...)` / `for (let _ = 0; ...)` loop variables with a simple unused name."""
    if not code:
        return code
    if canonical_lang == "python":
        if re.search(r"\bfor\s+_\s+in\b", code):
            var = _pick_unused_loop_var(code)
            code = re.sub(r"\bfor\s+_\s+in\b", f"for {var} in", code)
        return code
    if canonical_lang in ("javascript", "typescript"):
        if re.search(r"\bfor\s*\(\s*(?:let|var)\s+_\s*=", code):
            var = _pick_unused_loop_var(code)
            code = re.sub(
                r"\bfor\s*\(\s*(let|var)\s+_\s*=([^;]+);\s*_\s*([^;]+);\s*_\+\+\s*\)",
                rf"for (\1 {var} =\2; {var}\3; {var}++)",
                code,
            )
        return code
    return code


def _normalize_cpp_using_std(code: str) -> str:
    """Keeps only `#include <bits/stdc++.h>`, adds `using namespace std;`, strips `std::`, simplifies `cin >>`, and uses camelCase."""
    if not code:
        return code

    stripped = _CPP_STRING_OR_STD_RE.sub(
        lambda m: "" if m.group(0) == "std::" else m.group(0),
        code,
    )
    stripped = _simplify_cpp_temp_stoi(stripped)
    stripped = _snake_to_camel_cpp(stripped)

    lines = [
        line
        for line in stripped.splitlines()
        if not re.match(r"^\s*#\s*include\s*<[^>]+>", line)
        and not re.match(r"^\s*#[a-zA-Z0-9_/.]+>\s*$", line)
    ]

    while lines and not lines[0].strip():
        lines.pop(0)

    has_using_std = any(
        re.match(r"^\s*using\s+namespace\s+std\s*;", line) for line in lines
    )
    if has_using_std:
        lines.insert(0, "#include <bits/stdc++.h>")
    else:
        lines = ["#include <bits/stdc++.h>", "using namespace std;", "", *lines]

    return "\n".join(lines)


def _clean_translated_code(raw_code: str, canonical_lang: str) -> str:
    text = str(raw_code or "").replace("\r\n", "\n").strip()
    m = _FENCE_RE.match(text)
    if m:
        text = m.group(1).strip()
    cleaned = strip_language_comments(text, canonical_lang).strip()
    if cleaned and canonical_lang == "cpp":
        cleaned = _normalize_cpp_using_std(cleaned).strip()
    elif cleaned:
        cleaned = _snake_to_camel(cleaned, canonical_lang).strip()
    if cleaned:
        cleaned = _simplify_loop_underscores(cleaned, canonical_lang).strip()
    return (cleaned + "\n") if cleaned else ""


def _validate_translated_structure(code: str, canonical_lang: str) -> None:
    if not code or not code.strip():
        raise RuntimeError(f"Empty translation returned for {canonical_lang}.")
    if canonical_lang == "java" and "class Solution" not in code:
        raise RuntimeError("Translated Java code is missing `class Solution`.")
    if canonical_lang == "cpp" and "main(" not in code:
        raise RuntimeError("Translated C++ code is missing `main()`.")
    if canonical_lang == "go" and ("package main" not in code or "func main(" not in code):
        raise RuntimeError("Translated Go code must contain `package main` and `func main()`.")


def _build_translation_prompt(
    target_lang: str,
    python_buggy_code: str,
    title: str = "",
    description: str = "",
    test_cases: Optional[List[Dict[str, Any]]] = None,
) -> str:
    display_name, lang_rules = _LANGUAGE_GUIDANCE.get(
        target_lang, (target_lang.title(), "Produce a single runnable source file matching stdin/stdout.")
    )
    sample_io_block = ""
    if test_cases and isinstance(test_cases, list):
        first = test_cases[0] if isinstance(test_cases[0], dict) else {}
        if first:
            sample_io_block = (
                f"\nSample stdin:\n{first.get('input', '')!r}\n"
                f"Sample stdout produced by fixed program:\n{first.get('expected_output', '')!r}\n"
            )

    return (
        f"You are translating a debugging challenge starter file from Python 3 into {display_name}.\n\n"
        f"Challenge title: {title or 'Debugging Challenge'}\n"
        f"Problem description:\n{description or 'Translate stdin/stdout behavior identically.'}\n"
        f"{sample_io_block}\n"
        "STRICT RULES:\n"
        "1. Translate the Python starter code below faithfully into idiomatic target-language code with IDENTICAL stdin parsing, "
        "identical data structures/logic, and identical stdout formatting.\n"
        "2. PRESERVE THE EXACT LOGICAL BUG(S) present in the Python starter code. Do NOT fix the bug!\n"
        "3. The bug must remain fixable as a minimal surgical patch (1 to 3 edited lines) in the translated code.\n"
        "4. Include ZERO comments (no //, no /* */, no #), ZERO markdown explanations, and NO helper hint variable names.\n"
        "5. Use simple, clean `camelCase` variable and function names (NEVER `snake_case` with `_`), and keep stdin parsing simple.\n"
        f"6. Target language structure rule: {lang_rules}\n"
        '7. Respond ONLY with a valid JSON object of the exact form: {"code": "<complete source file>"}\n\n'
        f"Python buggy starter code to translate:\n```python\n{python_buggy_code}\n```"
    )


def _store_cached_translation(mode: str, problem_id: int, canonical_lang: str, code: str) -> None:
    key = (mode, int(problem_id), canonical_lang)
    with _MEM_CACHE_LOCK:
        _MEM_TRANSLATION_CACHE[key] = code
    save_sqlite_problem_translation(mode, int(problem_id), canonical_lang, code)
    save_supabase_problem_translation(mode, int(problem_id), canonical_lang, code)


def get_cached_translation(mode: str, problem_id: int, language: str) -> Optional[str]:
    """Checks 3-tier permanent cache: memory -> Supabase Postgres -> local SQLite."""
    norm_mode = normalize_mode(mode)
    canonical_lang = normalize_language_key(language)
    if canonical_lang == "python":
        return None
    key = (norm_mode, int(problem_id), canonical_lang)

    with _MEM_CACHE_LOCK:
        cached = _MEM_TRANSLATION_CACHE.get(key)
        if cached:
            return cached

    supa_code = fetch_supabase_problem_translation(norm_mode, int(problem_id), canonical_lang)
    if supa_code:
        cleaned = _clean_translated_code(supa_code, canonical_lang)
        if cleaned:
            with _MEM_CACHE_LOCK:
                _MEM_TRANSLATION_CACHE[key] = cleaned
            save_sqlite_problem_translation(norm_mode, int(problem_id), canonical_lang, cleaned)
            return cleaned

    sqlite_code = fetch_sqlite_problem_translation(norm_mode, int(problem_id), canonical_lang)
    if sqlite_code:
        cleaned = _clean_translated_code(sqlite_code, canonical_lang)
        if cleaned:
            with _MEM_CACHE_LOCK:
                _MEM_TRANSLATION_CACHE[key] = cleaned
            save_supabase_problem_translation(norm_mode, int(problem_id), canonical_lang, cleaned)
            return cleaned

    return None


def _extract_gemini_http_error(resp: httpx.Response) -> str:
    status_code = resp.status_code
    err_status = ""
    err_msg = ""
    try:
        body = resp.json()
        err_obj = body.get("error") if isinstance(body, dict) else None
        if isinstance(err_obj, dict):
            err_status = str(err_obj.get("status") or "").strip()
            err_msg = str(err_obj.get("message") or "").strip()
    except Exception:
        pass
    if not err_msg:
        err_msg = (resp.text or "").strip().replace("\n", " ")[:200]
    label = f"{status_code} {err_status}".strip()
    return f"{label}: {err_msg}" if err_msg else str(label or f"HTTP {status_code}")


def _call_translation_gemini_api(
    api_key: str,
    prompt: str,
    temperature: float = 0.15,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Calls Gemini models in priority order with a 15s read timeout per model and
    returns `(parsed_json, error_summary)` so real API errors (e.g. 429 RESOURCE_EXHAUSTED,
    ReadTimeout) propagate clearly when all models fail.
    """
    errors: List[str] = []

    for model_name in TRANSLATION_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        gen_config: Dict[str, Any] = {
            "temperature": temperature,
            "responseMimeType": "application/json",
        }
        if model_name.startswith("gemini-2.5"):
            gen_config["thinkingConfig"] = {"thinkingBudget": 0}
        elif any(ver in model_name for ver in ("gemini-3.5", "gemini-3.6", "gemini-3.7")):
            gen_config["thinkingConfig"] = {"thinkingLevel": "low"}

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_config,
        }

        try:
            resp = _TRANSLATION_HTTP.post(
                url,
                json=payload,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "x-goog-api-key": api_key,
                },
            )
            if resp.status_code != 200:
                detail = _extract_gemini_http_error(resp)
                logger.warning("Gemini translation %s HTTP %s", model_name, detail[:220])
                capture_service_exception(
                    RuntimeError(f"Gemini translation {model_name} HTTP {resp.status_code}"),
                    service="gemini_translation",
                    model=model_name,
                    status_code=resp.status_code,
                )
                errors.append(f"{model_name} -> {detail}")
                continue

            raw_data = resp.json()
            candidates = raw_data.get("candidates") or []
            if not candidates:
                detail = f"empty candidates ({str(raw_data)[:160]})"
                logger.warning("Gemini translation %s: %s", model_name, detail)
                capture_service_exception(
                    ValueError(f"Gemini translation {model_name} returned empty candidates"),
                    service="gemini_json",
                    model=model_name,
                )
                errors.append(f"{model_name} -> {detail}")
                continue

            parts = candidates[0].get("content", {}).get("parts") or []
            text_content = "".join(
                part["text"] for part in parts if "text" in part and not part.get("thought")
            ).strip()
            text_content = re.sub(
                r"<\s*(?:think|thought)\b[^>]*>[\s\S]*?(?:<\s*/\s*(?:think|thought)\s*>|$)",
                "",
                text_content,
                flags=re.IGNORECASE,
            ).strip()

            cleaned_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text_content, flags=re.IGNORECASE).strip()
            match = re.search(r"\{[\s\S]*\}", cleaned_text)
            if not match:
                detail = f"non-JSON response ({cleaned_text[:160]})"
                logger.warning("Gemini translation %s: %s", model_name, detail)
                capture_service_exception(
                    ValueError(f"Gemini translation {model_name} returned non-JSON response"),
                    service="gemini_json",
                    model=model_name,
                )
                errors.append(f"{model_name} -> {detail}")
                continue

            return json.loads(match.group(0), strict=False), None
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            logger.warning("Gemini translation %s failed (%s)", model_name, detail[:200])
            capture_service_exception(
                exc,
                service="gemini_json" if isinstance(exc, json.JSONDecodeError) else "gemini_translation",
                model=model_name,
            )
            errors.append(f"{model_name} -> {detail}")

    if not errors:
        return None, "no translation models attempted"

    # Prefer surfacing quota/429 errors if any model hit rate/daily quota
    quota_errors = [e for e in errors if "429" in e or "resource_exhausted" in e.lower() or "quota" in e.lower()]
    return None, (quota_errors[0] if quota_errors else errors[-1])


def _translate_via_gemini(
    canonical_lang: str,
    python_buggy_code: str,
    title: str = "",
    description: str = "",
    test_cases: Optional[List[Dict[str, Any]]] = None,
) -> str:
    api_key = _load_env_key()
    if not api_key:
        raise RuntimeError(
            f"Translation to {canonical_lang} requires GEMINI_API_KEY / GOOGLE_API_KEY when not cached yet."
        )
    prompt = _build_translation_prompt(
        target_lang=canonical_lang,
        python_buggy_code=python_buggy_code,
        title=title,
        description=description,
        test_cases=test_cases,
    )

    api_error: Optional[str] = None
    if _call_gemini_api is not _DEFAULT_CALL_GEMINI_API:
        parsed = _call_gemini_api(api_key, prompt, temperature=0.15)
    else:
        parsed, api_error = _call_translation_gemini_api(api_key, prompt, temperature=0.15)

    if not isinstance(parsed, dict):
        reason = api_error or f"Gemini returned no translation payload for {canonical_lang}."
        raise RuntimeError(f"Gemini translation failed for {canonical_lang}: {reason}")

    raw_code = parsed.get("code") or parsed.get("buggy_code") or ""
    cleaned = _clean_translated_code(raw_code, canonical_lang)
    _validate_translated_structure(cleaned, canonical_lang)
    return cleaned


def get_or_translate_problem_code(
    mode: str,
    problem_id: int,
    language: str,
    python_buggy_code: str,
    title: str = "",
    description: str = "",
    test_cases: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Returns clean Python starter code when language='python', or resolves/translates & permanently
    caches the requested language variant using the 3-tier permanent cache.
    """
    canonical_lang, _ = _resolve_language_config(language)
    if canonical_lang == "python":
        return strip_language_comments(python_buggy_code or "", "python")

    norm_mode = normalize_mode(mode)
    cached = get_cached_translation(norm_mode, int(problem_id), canonical_lang)
    if cached:
        return cached

    if not isinstance(python_buggy_code, str) or not python_buggy_code.strip():
        raise ValueError("Source Python starter code is empty and cannot be translated.")

    key_lock = _get_sync_key_lock((norm_mode, int(problem_id), canonical_lang))
    with key_lock:
        cached = get_cached_translation(norm_mode, int(problem_id), canonical_lang)
        if cached:
            return cached

        translated = _translate_via_gemini(
            canonical_lang=canonical_lang,
            python_buggy_code=python_buggy_code,
            title=title,
            description=description,
            test_cases=test_cases,
        )
        _store_cached_translation(norm_mode, int(problem_id), canonical_lang, translated)
        return translated


async def get_or_translate_problem_code_async(
    mode: str,
    problem_id: int,
    language: str,
    python_buggy_code: str,
    title: str = "",
    description: str = "",
    test_cases: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Async single-flight wrapper using per-key asyncio.Lock + thread offload for cache/Gemini calls."""
    canonical_lang, _ = _resolve_language_config(language)
    if canonical_lang == "python":
        return strip_language_comments(python_buggy_code or "", "python")

    norm_mode = normalize_mode(mode)
    async_lock = _get_async_key_lock((norm_mode, int(problem_id), canonical_lang))
    async with async_lock:
        return await asyncio.to_thread(
            get_or_translate_problem_code,
            norm_mode,
            int(problem_id),
            canonical_lang,
            python_buggy_code,
            title,
            description,
            test_cases,
        )
