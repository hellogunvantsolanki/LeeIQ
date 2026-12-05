"""
Single-trip batch compilation & execution wrappers for non-Python languages
(JavaScript, TypeScript, Java, C++, Go) matching Lee IQ's hardened Python
batch runner so multi-test submissions use 1 OnlineCompiler.io request.
"""

import json
import logging
import os
import re
import secrets
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_BATCH_OUTPUT_CAP = 4096
_BATCH_ERR_CAP = 1024

_REQUIRED_GO_PACKAGES = (
    "bufio",
    "bytes",
    "fmt",
    "io",
    "os",
    "strconv",
    "strings",
    "time",
)


def is_multilang_batch_enabled() -> bool:
    """Kill-switch env var MULTILANG_BATCH_ENABLED (default '1' / enabled)."""
    raw = os.getenv("MULTILANG_BATCH_ENABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def build_batched_stdin(test_cases: List[Dict[str, Any]]) -> str:
    """
    Encodes N test case stdin payloads as hex-per-line ASCII:
      <N>\\n<hex_utf8_input_0>\\n...
    Completely immune to CRLF translation, trailing newlines, null bytes, and Unicode.
    """
    parts = [f"{len(test_cases)}\n"]
    for tc in test_cases:
        raw_hex = str(tc.get("input", "")).encode("utf-8").hex()
        parts.append(f"{raw_hex}\n")
    return "".join(parts)


def _blank_c_comments_and_strings(
    code: str,
    *,
    allow_backtick: bool = True,
    keep_newlines: bool = True,
) -> str:
    """
    Returns an equal-length masked copy of C-like source code where comments
    (//, /* */) and string/char/backtick literals are replaced with spaces
    (preserving newlines) so structural searches never match inside literals.
    """
    n = len(code)
    out = list(code)
    i = 0
    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i < n and code[i] != "\n":
                out[i] = " "
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i < n:
                if code[i] == "*" and i + 1 < n and code[i + 1] == "/":
                    out[i] = " "
                    out[i + 1] = " "
                    i += 2
                    break
                if not (keep_newlines and code[i] == "\n"):
                    out[i] = " "
                i += 1
            continue
        if ch in ('"', "'") or (allow_backtick and ch == "`"):
            quote = ch
            out[i] = " "
            i += 1
            while i < n:
                c = code[i]
                if not (keep_newlines and c == "\n"):
                    out[i] = " "
                if c == "\\" and quote != "`" and i + 1 < n:
                    i += 1
                    if not (keep_newlines and code[i] == "\n"):
                        out[i] = " "
                    i += 1
                    continue
                if c == quote:
                    i += 1
                    break
                i += 1
            continue
        i += 1
    return "".join(out)


def _find_matching_brace(masked: str, open_idx: int) -> int:
    """Finds the matching '}' for '{' at open_idx using comment/string-masked code."""
    depth = 0
    for idx in range(open_idx, len(masked)):
        ch = masked[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    return -1


# ---------------------------------------------------------------------------
# Eligibility Checks & Source Transformers (Per Language)
# ---------------------------------------------------------------------------

def _check_js_eligibility(user_code: str) -> Tuple[bool, str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=True)
    if re.search(r"^\s*(?:import|export)\b", masked, re.MULTILINE):
        return False, "ES module import/export syntax is not eligible for CJS JS batching."
    if re.search(r"\breadline\b|process\.stdin\.(?:on|once|resume)\b", masked):
        return False, "Interactive readline/stream stdin is not eligible for JS batching."
    if re.search(r"\bawait\b", masked) and "async" not in masked:
        return False, "Top-level await is not eligible for synchronous JS batching."
    return True, ""


def _wrap_javascript(user_code: str, token: str) -> str:
    rec_prefix = f"__LIQ_REC_{token}__ "
    done_prefix = f"__LIQ_DONE_{token}__ "
    return (
        "'use strict';\n"
        "const __liqFs = require('fs');\n"
        "const __liqOrigReadFileSync = __liqFs.readFileSync.bind(__liqFs);\n"
        "const __liqOrigStdoutWrite = process.stdout.write.bind(process.stdout);\n"
        "const __liqRawStdin = __liqOrigReadFileSync(0, 'utf8');\n"
        "const __liqLines = __liqRawStdin.split(/\\r?\\n/);\n"
        "const __liqCount = parseInt((__liqLines[0] || '').trim(), 10) || 0;\n"
        "const __liqTests = [];\n"
        "for (let i = 0; i < __liqCount; i++) {\n"
        "  const hexLine = (__liqLines[i + 1] || '').trim();\n"
        "  __liqTests.push(hexLine ? Buffer.from(hexLine, 'hex').toString('utf8') : '');\n"
        "}\n"
        "function __liqRunUserCase() {\n"
        f"{user_code}\n"
        "}\n"
        "const __liqStartMs = Date.now();\n"
        "for (let __liqIdx = 0; __liqIdx < __liqTests.length; __liqIdx++) {\n"
        "  const __liqCurInput = __liqTests[__liqIdx];\n"
        "  let __liqStdinConsumed = false;\n"
        "  let __liqOut = '';\n"
        "  let __liqErr = '';\n"
        "  let __liqOk = true;\n"
        "  __liqFs.readFileSync = function(pathOrFd, options) {\n"
        "    if (pathOrFd === 0 || pathOrFd === '/dev/stdin') {\n"
        "      const dataStr = __liqStdinConsumed ? '' : __liqCurInput;\n"
        "      __liqStdinConsumed = true;\n"
        "      if (typeof options === 'string') return Buffer.from(dataStr, 'utf8').toString(options);\n"
        "      if (options && typeof options === 'object' && options.encoding) {\n"
        "        return Buffer.from(dataStr, 'utf8').toString(options.encoding);\n"
        "      }\n"
        "      return Buffer.from(dataStr, 'utf8');\n"
        "    }\n"
        "    return __liqOrigReadFileSync(pathOrFd, options);\n"
        "  };\n"
        "  process.stdout.write = function(chunk, encoding, cb) {\n"
        "    if (__liqOut.length < 4096) {\n"
        "      const str = Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk);\n"
        "      __liqOut += str.slice(0, 4096 - __liqOut.length);\n"
        "    }\n"
        "    if (typeof encoding === 'function') encoding();\n"
        "    else if (typeof cb === 'function') cb();\n"
        "    return true;\n"
        "  };\n"
        "  try {\n"
        "    __liqRunUserCase();\n"
        "  } catch (__liqE) {\n"
        "    __liqOk = false;\n"
        "    __liqErr = (__liqE && (__liqE.stack || __liqE.message)) ? String(__liqE.stack || __liqE.message) : String(__liqE);\n"
        "  } finally {\n"
        "    __liqFs.readFileSync = __liqOrigReadFileSync;\n"
        "    process.stdout.write = __liqOrigStdoutWrite;\n"
        "    const __liqRec = JSON.stringify({ idx: __liqIdx, ok: __liqOk, out: __liqOut.slice(0, 4096), err: __liqErr.slice(0, 1024) });\n"
        f"    __liqOrigStdoutWrite({json.dumps(rec_prefix)} + __liqRec + '\\n');\n"
        "  }\n"
        "}\n"
        f"__liqOrigStdoutWrite({json.dumps(done_prefix)} + String(Math.max(1, Date.now() - __liqStartMs)) + '\\n');\n"
    )


_TS_IMPORT_LINE_RE = re.compile(
    r"^[ \t]*import\s+(?:type\s+)?(?:(\*\s+as\s+[A-Za-z_$][\w$]*|\{[^}]+\}|[A-Za-z_$][\w$]*(?:\s*,\s*\{[^}]+\})?)\s+from\s+)?(['\"][^'\"]+['\"])\s*;?[ \t]*$",
    re.MULTILINE,
)


def _check_ts_eligibility(user_code: str) -> Tuple[bool, str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=True)
    if re.search(r"^\s*export\b", masked, re.MULTILINE):
        return False, "ES module export syntax is not eligible for TS batching."
    if re.search(r"\breadline\b|process\.stdin\.(?:on|once|resume)\b", masked):
        return False, "Interactive readline/stream stdin is not eligible for TS batching."
    if re.search(r"\bawait\b", masked) and "async" not in masked:
        return False, "Top-level await is not eligible for synchronous TS batching."
    for m in re.finditer(r"^\s*import\b", masked, re.MULTILINE):
        before = masked[: m.start()]
        if before.count("{") != before.count("}"):
            return False, "Nested import syntax is not eligible for TS batching."
    return True, ""


def _wrap_typescript(user_code: str, token: str) -> str:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=True)
    hoisted_other_imports: List[str] = []
    seen_imports = set()
    fs_namespace_aliases: List[str] = []
    fs_named_bindings: List[str] = []
    spans_to_remove: List[Tuple[int, int]] = []

    for m in _TS_IMPORT_LINE_RE.finditer(user_code):
        # Verify match starts outside comments/strings via masked text at start
        if masked[m.start() : m.start() + 6].strip() != "import":
            continue
        binding = (m.group(1) or "").strip()
        mod_raw = m.group(2).strip()
        mod_name = mod_raw[1:-1]
        spans_to_remove.append((m.start(), m.end()))

        if mod_name in ("fs", "node:fs"):
            ns_match = re.match(r"^\*\s+as\s+([A-Za-z_$][\w$]*)$", binding)
            if ns_match:
                fs_namespace_aliases.append(ns_match.group(1))
            elif binding.startswith("{") and binding.endswith("}"):
                fs_named_bindings.append(binding)
            elif binding:
                fs_namespace_aliases.append(binding.split(",")[0].strip())
        else:
            stmt = m.group(0).strip()
            if not stmt.endswith(";"):
                stmt += ";"
            if stmt not in seen_imports:
                seen_imports.add(stmt)
                hoisted_other_imports.append(stmt)

    # Remove hoisted import spans from body (preserve positions via reverse slicing)
    body = user_code
    for start, end in reversed(spans_to_remove):
        body = body[:start] + body[end:]

    fs_shims: List[str] = []
    for alias in dict.fromkeys(fs_namespace_aliases):
        fs_shims.append(f"const {alias} = __liqActiveFs;")
    for named in fs_named_bindings:
        fs_shims.append(f"const {named} = __liqActiveFs;")
    shim_block = ("\n".join(fs_shims) + "\n") if fs_shims else ""

    other_imports_block = ("\n".join(hoisted_other_imports) + "\n") if hoisted_other_imports else ""
    rec_prefix = f"__LIQ_REC_{token}__ "
    done_prefix = f"__LIQ_DONE_{token}__ "

    return (
        "import * as __liqFs from 'fs';\n"
        f"{other_imports_block}"
        "const __liqRawStdin: string = __liqFs.readFileSync(0, 'utf8');\n"
        "const __liqLines: string[] = __liqRawStdin.split(/\\r?\\n/);\n"
        "const __liqCount: number = parseInt((__liqLines[0] || '').trim(), 10) || 0;\n"
        "const __liqTests: string[] = [];\n"
        "for (let i = 0; i < __liqCount; i++) {\n"
        "  const hexLine = (__liqLines[i + 1] || '').trim();\n"
        "  __liqTests.push(hexLine ? Buffer.from(hexLine, 'hex').toString('utf8') : '');\n"
        "}\n"
        "const __liqOrigStdoutWrite = process.stdout.write.bind(process.stdout);\n"
        "function __liqRunUserCase(__liqActiveFs: typeof __liqFs): void {\n"
        f"{shim_block}"
        f"{body}\n"
        "}\n"
        "const __liqStartMs = Date.now();\n"
        "for (let __liqIdx = 0; __liqIdx < __liqTests.length; __liqIdx++) {\n"
        "  const __liqCurInput = __liqTests[__liqIdx];\n"
        "  let __liqStdinConsumed = false;\n"
        "  let __liqOut = '';\n"
        "  let __liqErr = '';\n"
        "  let __liqOk = true;\n"
        "  const __liqCaseFs: typeof __liqFs = {\n"
        "    ...__liqFs,\n"
        "    readFileSync: ((pathOrFd: any, options?: any): any => {\n"
        "      if (pathOrFd === 0 || pathOrFd === '/dev/stdin') {\n"
        "        const dataStr = __liqStdinConsumed ? '' : __liqCurInput;\n"
        "        __liqStdinConsumed = true;\n"
        "        if (typeof options === 'string') return Buffer.from(dataStr, 'utf8').toString(options as BufferEncoding);\n"
        "        if (options && typeof options === 'object' && options.encoding) {\n"
        "          return Buffer.from(dataStr, 'utf8').toString(options.encoding);\n"
        "        }\n"
        "        return Buffer.from(dataStr, 'utf8');\n"
        "      }\n"
        "      return __liqFs.readFileSync(pathOrFd, options);\n"
        "    }) as typeof __liqFs.readFileSync,\n"
        "  };\n"
        "  (process.stdout as any).write = (chunk: any, encoding?: any, cb?: any): boolean => {\n"
        "    if (__liqOut.length < 4096) {\n"
        "      const str = Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk);\n"
        "      __liqOut += str.slice(0, 4096 - __liqOut.length);\n"
        "    }\n"
        "    if (typeof encoding === 'function') encoding();\n"
        "    else if (typeof cb === 'function') cb();\n"
        "    return true;\n"
        "  };\n"
        "  try {\n"
        "    __liqRunUserCase(__liqCaseFs);\n"
        "  } catch (__liqE: unknown) {\n"
        "    __liqOk = false;\n"
        "    __liqErr = __liqE instanceof Error ? (__liqE.stack || __liqE.message) : String(__liqE);\n"
        "  } finally {\n"
        "    (process.stdout as any).write = __liqOrigStdoutWrite;\n"
        "    const __liqRec = JSON.stringify({ idx: __liqIdx, ok: __liqOk, out: __liqOut.slice(0, 4096), err: __liqErr.slice(0, 1024) });\n"
        f"    __liqOrigStdoutWrite({json.dumps(rec_prefix)} + __liqRec + '\\n');\n"
        "  }\n"
        "}\n"
        f"__liqOrigStdoutWrite({json.dumps(done_prefix)} + String(Math.max(1, Date.now() - __liqStartMs)) + '\\n');\n"
    )


_JAVA_IMPORT_RE = re.compile(r"^[ \t]*import\s+(?:static\s+)?[A-Za-z0-9_.*$]+\s*;\s*$", re.MULTILINE)
_JAVA_MAIN_RE = re.compile(
    r"\b(?:public\s+static|static\s+public)\s+void\s+main\s*\(\s*String\b(?:\s*\[\s*\]|\s*\.\.\.)\s+[A-Za-z_$][\w$]*(?:\s*\[\s*\])?\s*\)"
)


def _check_java_eligibility(user_code: str) -> Tuple[bool, str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=False)
    if re.search(r"^\s*package\s+[A-Za-z0-9_.]+;", masked, re.MULTILINE):
        return False, "Java package declarations are not eligible for Solution.java batching."
    if not re.search(r"\bpublic\s+class\s+Solution\b", masked):
        return False, "Missing 'public class Solution' entry class for Java batching."
    main_matches = list(_JAVA_MAIN_RE.finditer(masked))
    if len(main_matches) != 1:
        return False, "Expected exactly one 'public static void main(String[] ...)' for Java batching."
    return True, ""


def _wrap_java(user_code: str, token: str) -> Optional[str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=False)
    cls_match = re.search(r"\bpublic\s+class\s+Solution\b", masked)
    main_matches = list(_JAVA_MAIN_RE.finditer(masked))
    if not cls_match or len(main_matches) != 1:
        return None

    cls_open = masked.find("{", cls_match.end())
    if cls_open == -1:
        return None
    cls_close = _find_matching_brace(masked, cls_open)
    if cls_close == -1:
        return None

    main_m = main_matches[0]
    # Rename `main` token inside user's Solution class to `__liqUserMain`
    main_word_start = user_code.find("main", main_m.start(), main_m.end())
    if main_word_start == -1:
        return None
    transformed = (
        user_code[:main_word_start]
        + "__liqUserMain"
        + user_code[main_word_start + 4 :]
    )
    # Adjust cls_close offset after replacing "main" (4 chars) -> "__liqUserMain" (13 chars)
    cls_close_adj = cls_close + (len("__liqUserMain") - 4)

    # Hoist & deduplicate import statements cleanly from the top
    masked_t = _blank_c_comments_and_strings(transformed, allow_backtick=False)
    required_imports = [
        "import java.io.*;",
        "import java.nio.charset.StandardCharsets;",
    ]
    hoisted_imports: List[str] = list(required_imports)
    seen_imports = set(required_imports)
    import_spans: List[Tuple[int, int]] = []

    for m in _JAVA_IMPORT_RE.finditer(transformed):
        if masked_t[m.start() : m.end()].strip().startswith("import"):
            stmt = " ".join(m.group(0).strip().split())
            if stmt not in seen_imports:
                seen_imports.add(stmt)
                hoisted_imports.append(stmt)
            import_spans.append((m.start(), m.end()))

    harness_methods = (
        "\n    private static String __liqJsonEscape(String s) {\n"
        "        if (s == null) return \"\";\n"
        "        StringBuilder sb = new StringBuilder(s.length() + 16);\n"
        "        for (int i = 0; i < s.length(); i++) {\n"
        "            char c = s.charAt(i);\n"
        "            if (c == '\\\\') sb.append(\"\\\\\\\\\");\n"
        "            else if (c == '\"') sb.append(\"\\\\\\\"\");\n"
        "            else if (c == '\\n') sb.append(\"\\\\n\");\n"
        "            else if (c == '\\r') sb.append(\"\\\\r\");\n"
        "            else if (c == '\\t') sb.append(\"\\\\t\");\n"
        "            else if (c < 0x20) sb.append(String.format(\"\\\\u%04x\", (int) c));\n"
        "            else sb.append(c);\n"
        "        }\n"
        "        return sb.toString();\n"
        "    }\n\n"
        "    private static String __liqReadLine(InputStream in) throws Exception {\n"
        "        ByteArrayOutputStream buf = new ByteArrayOutputStream();\n"
        "        int b;\n"
        "        while ((b = in.read()) != -1) {\n"
        "            if (b == '\\n') break;\n"
        "            if (b != '\\r') buf.write(b);\n"
        "        }\n"
        "        return buf.toString(\"UTF-8\");\n"
        "    }\n\n"
        "    private static byte[] __liqHexDecode(String hex) {\n"
        "        int len = hex.length();\n"
        "        byte[] out = new byte[len / 2];\n"
        "        for (int i = 0; i + 1 < len; i += 2) {\n"
        "            out[i / 2] = (byte) ((Character.digit(hex.charAt(i), 16) << 4) + Character.digit(hex.charAt(i + 1), 16));\n"
        "        }\n"
        "        return out;\n"
        "    }\n\n"
        "    private static byte[][] __liqReadBatchInputs(InputStream in) throws Exception {\n"
        "        String cntLine = __liqReadLine(in).trim();\n"
        "        int count = cntLine.isEmpty() ? 0 : Integer.parseInt(cntLine);\n"
        "        byte[][] inputs = new byte[count][];\n"
        "        for (int i = 0; i < count; i++) {\n"
        "            String hexLine = __liqReadLine(in).trim();\n"
        "            inputs[i] = __liqHexDecode(hexLine);\n"
        "        }\n"
        "        return inputs;\n"
        "    }\n\n"
        "    public static void main(String[] __liqArgs) throws Exception {\n"
        "        InputStream __liqOrigIn = System.in;\n"
        "        PrintStream __liqOrigOut = System.out;\n"
        "        byte[][] __liqInputs = __liqReadBatchInputs(__liqOrigIn);\n"
        "        long __liqStartNs = System.nanoTime();\n"
        "        for (int __liqIdx = 0; __liqIdx < __liqInputs.length; __liqIdx++) {\n"
        "            ByteArrayOutputStream __liqBaos = new ByteArrayOutputStream();\n"
        "            boolean __liqOk = true;\n"
        "            String __liqErr = \"\";\n"
        "            try {\n"
        "                System.setIn(new ByteArrayInputStream(__liqInputs[__liqIdx]));\n"
        "                System.setOut(new PrintStream(__liqBaos, true, \"UTF-8\"));\n"
        "                __liqUserMain(new String[0]);\n"
        "            } catch (Throwable __liqT) {\n"
        "                __liqOk = false;\n"
        "                String msg = __liqT.getMessage();\n"
        "                __liqErr = __liqT.getClass().getName() + (msg != null ? \": \" + msg : \"\");\n"
        "            } finally {\n"
        "                System.out.flush();\n"
        "                System.setOut(__liqOrigOut);\n"
        "                System.setIn(__liqOrigIn);\n"
        "                String __liqOutStr = __liqBaos.toString(\"UTF-8\");\n"
        "                if (__liqOutStr.length() > 4096) __liqOutStr = __liqOutStr.substring(0, 4096);\n"
        "                if (__liqErr.length() > 1024) __liqErr = __liqErr.substring(0, 1024);\n"
        f"                __liqOrigOut.println(\"__LIQ_REC_{token}__ {{\\\"idx\\\":\" + __liqIdx + \",\\\"ok\\\":\" + __liqOk + \",\\\"out\\\":\\\"\" + __liqJsonEscape(__liqOutStr) + \"\\\",\\\"err\\\":\\\"\" + __liqJsonEscape(__liqErr) + \"\\\"}}\");\n"
        "            }\n"
        "        }\n"
        "        long __liqElapsedMs = Math.max(1L, (System.nanoTime() - __liqStartNs) / 1_000_000L);\n"
        f"        __liqOrigOut.println(\"__LIQ_DONE_{token}__ \" + __liqElapsedMs);\n"
        "    }\n"
    )

    with_harness = transformed[:cls_close_adj] + harness_methods + transformed[cls_close_adj:]
    for start, end in reversed(import_spans):
        with_harness = with_harness[:start] + with_harness[end:]

    return "\n".join(hoisted_imports) + "\n\n" + with_harness.lstrip("\r\n")


_CPP_MAIN_RE = re.compile(r"\b(?:int|signed)\s+main\s*\(([^)]*)\)")


def _check_cpp_eligibility(user_code: str) -> Tuple[bool, str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=False)
    if re.search(r"#\s*define\s+main\b", masked):
        return False, "Macro redefinition of main is not eligible for C++ batching."
    if re.search(r"\b(?:scanf|sscanf|fscanf|getchar|gets|fgets|fread|printf|puts)\s*\(", masked):
        return False, "C stdio I/O calls (scanf/printf/getchar) are not eligible for C++ stream batching."
    mains = list(_CPP_MAIN_RE.finditer(masked))
    if len(mains) != 1:
        return False, "Expected exactly one top-level int main(...) for C++ batching."
    m = mains[0]
    after = masked[m.end() :]
    brace_rel = after.find("{")
    if brace_rel == -1:
        return False, "Missing opening brace on main() for C++ batching."
    open_idx = m.end() + brace_rel
    if _find_matching_brace(masked, open_idx) == -1:
        return False, "Unbalanced braces in C++ main()."
    return True, ""


def _wrap_cpp(user_code: str, token: str) -> Optional[str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=False)
    mains = list(_CPP_MAIN_RE.finditer(masked))
    if len(mains) != 1:
        return None
    m = mains[0]
    main_args = m.group(1).strip()
    open_idx = masked.find("{", m.end())
    if open_idx == -1:
        return None
    close_idx = _find_matching_brace(masked, open_idx)
    if close_idx == -1:
        return None

    main_word = user_code.find("main", m.start(), m.end())
    if main_word == -1:
        return None

    # Inject explicit `return 0;` before user's main closing brace to avoid -O2 UB
    with_ret = (
        user_code[:main_word]
        + "__liq_user_main"
        + user_code[main_word + 4 : close_idx]
        + "\n    return 0;\n"
        + user_code[close_idx:]
    )
    user_call = "__liq_user_main(0, nullptr)" if (main_args and main_args != "void") else "__liq_user_main()"

    required_headers = (
        "#include <iostream>\n"
        "#include <sstream>\n"
        "#include <string>\n"
        "#include <vector>\n"
        "#include <chrono>\n"
        "#include <exception>\n"
        "#include <cstdio>\n"
    )

    cpp_harness = (
        "\n\nstatic std::string __liq_json_escape(const std::string& s) {\n"
        "    std::string out;\n"
        "    out.reserve(s.size() + 16);\n"
        "    for (unsigned char c : s) {\n"
        "        if (c == '\\\\') out += \"\\\\\\\\\";\n"
        "        else if (c == '\"') out += \"\\\\\\\"\";\n"
        "        else if (c == '\\n') out += \"\\\\n\";\n"
        "        else if (c == '\\r') out += \"\\\\r\";\n"
        "        else if (c == '\\t') out += \"\\\\t\";\n"
        "        else if (c < 0x20) {\n"
        "            char buf[8];\n"
        "            std::snprintf(buf, sizeof(buf), \"\\\\u%04x\", (unsigned int)c);\n"
        "            out += buf;\n"
        "        } else {\n"
        "            out.push_back((char)c);\n"
        "        }\n"
        "    }\n"
        "    return out;\n"
        "}\n\n"
        "static std::string __liq_hex_decode(const std::string& hex) {\n"
        "    auto nibble = [](char c) -> int {\n"
        "        if (c >= '0' && c <= '9') return c - '0';\n"
        "        if (c >= 'a' && c <= 'f') return c - 'a' + 10;\n"
        "        if (c >= 'A' && c <= 'F') return c - 'A' + 10;\n"
        "        return 0;\n"
        "    };\n"
        "    std::string out;\n"
        "    out.reserve(hex.size() / 2);\n"
        "    for (size_t i = 0; i + 1 < hex.size(); i += 2) {\n"
        "        out.push_back((char)((nibble(hex[i]) << 4) | nibble(hex[i + 1])));\n"
        "    }\n"
        "    return out;\n"
        "}\n\n"
        "int main() {\n"
        "    std::string __liq_count_line;\n"
        "    if (!std::getline(std::cin, __liq_count_line)) return 0;\n"
        "    int __liq_count = 0;\n"
        "    try { __liq_count = std::stoi(__liq_count_line); } catch (...) { __liq_count = 0; }\n"
        "    std::vector<std::string> __liq_inputs;\n"
        "    __liq_inputs.reserve(__liq_count > 0 ? __liq_count : 0);\n"
        "    for (int __liq_i = 0; __liq_i < __liq_count; ++__liq_i) {\n"
        "        std::string __liq_hex_line;\n"
        "        if (!std::getline(std::cin, __liq_hex_line)) break;\n"
        "        while (!__liq_hex_line.empty() && (__liq_hex_line.back() == '\\r' || __liq_hex_line.back() == ' ')) {\n"
        "            __liq_hex_line.pop_back();\n"
        "        }\n"
        "        __liq_inputs.push_back(__liq_hex_decode(__liq_hex_line));\n"
        "    }\n"
        "    std::streambuf* __liq_orig_cin = std::cin.rdbuf();\n"
        "    std::streambuf* __liq_orig_cout = std::cout.rdbuf();\n"
        "    auto __liq_start = std::chrono::steady_clock::now();\n"
        "    for (size_t __liq_idx = 0; __liq_idx < __liq_inputs.size(); ++__liq_idx) {\n"
        "        std::istringstream __liq_iss(__liq_inputs[__liq_idx]);\n"
        "        std::ostringstream __liq_oss;\n"
        "        bool __liq_ok = true;\n"
        "        std::string __liq_err;\n"
        "        std::cin.clear();\n"
        "        std::cout.clear();\n"
        "        std::cin.rdbuf(__liq_iss.rdbuf());\n"
        "        std::cout.rdbuf(__liq_oss.rdbuf());\n"
        "        try {\n"
        f"            {user_call};\n"
        "        } catch (const std::exception& __liq_e) {\n"
        "            __liq_ok = false;\n"
        "            __liq_err = __liq_e.what();\n"
        "        } catch (...) {\n"
        "            __liq_ok = false;\n"
        "            __liq_err = \"Unhandled C++ exception\";\n"
        "        }\n"
        "        std::cout.flush();\n"
        "        std::cin.rdbuf(__liq_orig_cin);\n"
        "        std::cout.rdbuf(__liq_orig_cout);\n"
        "        std::cin.clear();\n"
        "        std::cout.clear();\n"
        "        std::string __liq_out = __liq_oss.str();\n"
        "        if (__liq_out.size() > 4096) __liq_out.resize(4096);\n"
        "        if (__liq_err.size() > 1024) __liq_err.resize(1024);\n"
        f"        std::cout << \"__LIQ_REC_{token}__ {{\\\"idx\\\":\" << __liq_idx\n"
        "                  << \",\\\"ok\\\":\" << (__liq_ok ? \"true\" : \"false\")\n"
        "                  << \",\\\"out\\\":\\\"\" << __liq_json_escape(__liq_out)\n"
        "                  << \"\\\",\\\"err\\\":\\\"\" << __liq_json_escape(__liq_err) << \"\\\"}\\n\";\n"
        "    }\n"
        "    auto __liq_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - __liq_start).count();\n"
        f"    std::cout << \"__LIQ_DONE_{token}__ \" << (__liq_ms > 0 ? __liq_ms : 1) << \"\\n\";\n"
        "    return 0;\n"
        "}\n"
    )
    return required_headers + with_ret + cpp_harness


_GO_PACKAGE_RE = re.compile(r"^[ \t]*package\s+main\b[ \t]*$", re.MULTILINE)
_GO_SINGLE_IMPORT_RE = re.compile(
    r'^[ \t]*import\s+(?:([A-Za-z_][\w]*|\.)\s+)?"([^"]+)"[ \t]*$', re.MULTILINE
)
_GO_GROUP_IMPORT_RE = re.compile(r"^[ \t]*import\s*\(([\s\S]*?)\)", re.MULTILINE)
_GO_IMPORT_SPEC_RE = re.compile(r'^(?:([A-Za-z_][\w]*|\.)\s+)?"([^"]+)"$')


def _parse_go_imports(user_code: str, masked: str) -> Tuple[List[Tuple[str, str]], List[Tuple[int, int]]]:
    imports: List[Tuple[str, str]] = []
    spans: List[Tuple[int, int]] = []

    for m in _GO_GROUP_IMPORT_RE.finditer(user_code):
        if not masked[m.start() : m.end()].strip().startswith("import"):
            continue
        spans.append((m.start(), m.end()))
        for line in m.group(1).splitlines():
            clean = line.strip()
            if not clean or clean.startswith("//"):
                continue
            if "//" in clean:
                clean = clean.split("//", 1)[0].strip()
            spec_m = _GO_IMPORT_SPEC_RE.match(clean)
            if spec_m:
                imports.append((spec_m.group(1) or "", spec_m.group(2)))

    for m in _GO_SINGLE_IMPORT_RE.finditer(user_code):
        if not masked[m.start() : m.end()].strip().startswith("import"):
            continue
        spans.append((m.start(), m.end()))
        imports.append((m.group(1) or "", m.group(2)))

    return imports, spans


def _check_go_eligibility(user_code: str) -> Tuple[bool, str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=True)
    if not _GO_PACKAGE_RE.search(masked):
        return False, "Missing 'package main' for Go batching."
    mains = list(re.finditer(r"\bfunc\s+main\s*\(\s*\)", masked))
    if len(mains) != 1:
        return False, "Expected exactly one 'func main()' for Go batching."
    user_imports, _ = _parse_go_imports(user_code, masked)
    for alias, path in user_imports:
        if path in _REQUIRED_GO_PACKAGES and alias in ("_", "."):
            return False, f"Blank/dot import of {path} conflicts with Go batch harness."
    return True, ""


def _wrap_go(user_code: str, token: str) -> Optional[str]:
    masked = _blank_c_comments_and_strings(user_code, allow_backtick=True)
    pkg_m = _GO_PACKAGE_RE.search(masked)
    mains = list(re.finditer(r"\bfunc\s+main\s*\(\s*\)", masked))
    if not pkg_m or len(mains) != 1:
        return None

    user_imports, import_spans = _parse_go_imports(user_code, masked)

    # Deduplicate imports cleanly: keep each package path ONCE unless user aliased a required stdlib pkg
    pkg_ref: Dict[str, str] = {}
    final_imports: List[Tuple[str, str]] = []
    seen_specs = set()

    for alias, path in user_imports:
        spec = (alias, path)
        if spec not in seen_specs:
            seen_specs.add(spec)
            final_imports.append(spec)
        if path in _REQUIRED_GO_PACKAGES and path not in pkg_ref and alias not in ("_", "."):
            pkg_ref[path] = alias if alias else path

    for req_pkg in _REQUIRED_GO_PACKAGES:
        if req_pkg not in pkg_ref:
            # User didn't import req_pkg at all -> import cleanly under default name
            if ("", req_pkg) not in seen_specs:
                seen_specs.add(("", req_pkg))
                final_imports.append(("", req_pkg))
            pkg_ref[req_pkg] = req_pkg

    main_m = mains[0]
    main_word = user_code.find("main", main_m.start(), main_m.end())
    if main_word == -1:
        return None
    transformed = user_code[:main_word] + "__liqUserMain" + user_code[main_word + 4 :]

    # Remove package declaration and old imports cleanly
    remove_spans = [(pkg_m.start(), pkg_m.end())] + import_spans
    # Sort descending without overlap check
    for start, end in sorted(remove_spans, key=lambda x: x[0], reverse=True):
        transformed = transformed[:start] + transformed[end:]

    import_lines = []
    for alias, path in final_imports:
        if alias:
            import_lines.append(f'\t{alias} "{path}"')
        else:
            import_lines.append(f'\t"{path}"')
    import_block = "import (\n" + "\n".join(import_lines) + "\n)\n"

    b = pkg_ref["bufio"]
    by = pkg_ref["bytes"]
    f = pkg_ref["fmt"]
    i = pkg_ref["io"]
    o = pkg_ref["os"]
    sc = pkg_ref["strconv"]
    st = pkg_ref["strings"]
    tm = pkg_ref["time"]

    go_harness = (
        "\nfunc __liqJsonEscape(s string) string {\n"
        f"\tvar sb {st}.Builder\n"
        "\tsb.Grow(len(s) + 16)\n"
        "\tfor _, r := range s {\n"
        "\t\tswitch r {\n"
        "\t\tcase '\\\\':\n"
        "\t\t\tsb.WriteString(\"\\\\\\\\\")\n"
        "\t\tcase '\"':\n"
        "\t\t\tsb.WriteString(\"\\\\\\\"\")\n"
        "\t\tcase '\\n':\n"
        "\t\t\tsb.WriteString(\"\\\\n\")\n"
        "\t\tcase '\\r':\n"
        "\t\t\tsb.WriteString(\"\\\\r\")\n"
        "\t\tcase '\\t':\n"
        "\t\t\tsb.WriteString(\"\\\\t\")\n"
        "\t\tdefault:\n"
        "\t\t\tif r < 0x20 {\n"
        f"\t\t\t\tsb.WriteString({f}.Sprintf(\"\\\\u%04x\", r))\n"
        "\t\t\t} else {\n"
        "\t\t\t\tsb.WriteRune(r)\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn sb.String()\n"
        "}\n\n"
        "func __liqHexDecode(hexStr string) []byte {\n"
        "\tn := len(hexStr) / 2\n"
        "\tout := make([]byte, n)\n"
        "\tnib := func(c byte) byte {\n"
        "\t\tswitch {\n"
        "\t\tcase c >= '0' && c <= '9':\n"
        "\t\t\treturn c - '0'\n"
        "\t\tcase c >= 'a' && c <= 'f':\n"
        "\t\t\treturn c - 'a' + 10\n"
        "\t\tcase c >= 'A' && c <= 'F':\n"
        "\t\t\treturn c - 'A' + 10\n"
        "\t\t}\n"
        "\t\treturn 0\n"
        "\t}\n"
        "\tfor idx := 0; idx < n; idx++ {\n"
        "\t\tout[idx] = (nib(hexStr[idx*2]) << 4) | nib(hexStr[idx*2+1])\n"
        "\t}\n"
        "\treturn out\n"
        "}\n\n"
        f"func __liqReadInputs() [][]byte {{\n"
        f"\trdr := {b}.NewReader({o}.Stdin)\n"
        "\tcntLine, err := rdr.ReadString('\\n')\n"
        f"\tif err != nil && err != {i}.EOF {{\n"
        "\t\treturn nil\n"
        "\t}\n"
        f"\tcount, _ := {sc}.Atoi({st}.TrimSpace(cntLine))\n"
        "\tinputs := make([][]byte, 0, count)\n"
        "\tfor idx := 0; idx < count; idx++ {\n"
        "\t\thexLine, lerr := rdr.ReadString('\\n')\n"
        f"\t\tif lerr != nil && lerr != {i}.EOF && len(hexLine) == 0 {{\n"
        "\t\t\tbreak\n"
        "\t\t}\n"
        f"\t\tinputs = append(inputs, __liqHexDecode({st}.TrimSpace(hexLine)))\n"
        "\t}\n"
        "\treturn inputs\n"
        "}\n\n"
        "func main() {\n"
        f"\t__liqOrigIn := {o}.Stdin\n"
        f"\t__liqOrigOut := {o}.Stdout\n"
        "\t__liqInputs := __liqReadInputs()\n"
        f"\t__liqStart := {tm}.Now()\n"
        "\tfor __liqIdx, __liqInput := range __liqInputs {\n"
        "\t\t__liqOk := true\n"
        "\t\t__liqErr := \"\"\n"
        "\t\t__liqOut := \"\"\n"
        "\t\tfunc() {\n"
        f"\t\t\t__liqTmp, __liqTmpErr := {o}.CreateTemp(\"\", \"liqin*\")\n"
        "\t\t\tif __liqTmpErr != nil {\n"
        "\t\t\t\t__liqOk = false\n"
        "\t\t\t\t__liqErr = __liqTmpErr.Error()\n"
        "\t\t\t\treturn\n"
        "\t\t\t}\n"
        "\t\t\t__liqTmpPath := __liqTmp.Name()\n"
        "\t\t\t_, _ = __liqTmp.Write(__liqInput)\n"
        "\t\t\t_ = __liqTmp.Close()\n"
        f"\t\t\tdefer {o}.Remove(__liqTmpPath)\n"
        f"\t\t\t__liqInFile, __liqOpenErr := {o}.Open(__liqTmpPath)\n"
        "\t\t\tif __liqOpenErr != nil {\n"
        "\t\t\t\t__liqOk = false\n"
        "\t\t\t\t__liqErr = __liqOpenErr.Error()\n"
        "\t\t\t\treturn\n"
        "\t\t\t}\n"
        "\t\t\tdefer __liqInFile.Close()\n"
        f"\t\t\t__liqPr, __liqPw, __liqPipeErr := {o}.Pipe()\n"
        "\t\t\tif __liqPipeErr != nil {\n"
        "\t\t\t\t__liqOk = false\n"
        "\t\t\t\t__liqErr = __liqPipeErr.Error()\n"
        "\t\t\t\treturn\n"
        "\t\t\t}\n"
        "\t\t\t__liqDoneCh := make(chan string, 1)\n"
        "\t\t\tgo func() {\n"
        f"\t\t\t\tvar buf {by}.Buffer\n"
        f"\t\t\t\t_, _ = {i}.Copy(&buf, __liqPr)\n"
        "\t\t\t\t_ = __liqPr.Close()\n"
        "\t\t\t\t__liqDoneCh <- buf.String()\n"
        "\t\t\t}()\n"
        f"\t\t\t{o}.Stdin = __liqInFile\n"
        f"\t\t\t{o}.Stdout = __liqPw\n"
        "\t\t\tfunc() {\n"
        "\t\t\t\tdefer func() {\n"
        "\t\t\t\t\tif r := recover(); r != nil {\n"
        "\t\t\t\t\t\t__liqOk = false\n"
        f"\t\t\t\t\t\t__liqErr = {f}.Sprintf(\"panic: %v\", r)\n"
        "\t\t\t\t\t}\n"
        "\t\t\t\t}()\n"
        "\t\t\t\t__liqUserMain()\n"
        "\t\t\t}()\n"
        f"\t\t\t{o}.Stdin = __liqOrigIn\n"
        f"\t\t\t{o}.Stdout = __liqOrigOut\n"
        "\t\t\t_ = __liqPw.Close()\n"
        "\t\t\t__liqOut = <-__liqDoneCh\n"
        "\t\t}()\n"
        "\t\tif len(__liqOut) > 4096 {\n"
        "\t\t\t__liqOut = __liqOut[:4096]\n"
        "\t\t}\n"
        "\t\tif len(__liqErr) > 1024 {\n"
        "\t\t\t__liqErr = __liqErr[:1024]\n"
        "\t\t}\n"
        f"\t\t_, _ = {f}.Fprintf(__liqOrigOut, \"__LIQ_REC_{token}__ {{\\\"idx\\\":%d,\\\"ok\\\":%t,\\\"out\\\":\\\"%s\\\",\\\"err\\\":\\\"%s\\\"}}\\n\", __liqIdx, __liqOk, __liqJsonEscape(__liqOut), __liqJsonEscape(__liqErr))\n"
        "\t}\n"
        f"\t__liqMs := {tm}.Since(__liqStart).Milliseconds()\n"
        "\tif __liqMs < 1 {\n"
        "\t\t__liqMs = 1\n"
        "\t}\n"
        f"\t_, _ = {f}.Fprintf(__liqOrigOut, \"__LIQ_DONE_{token}__ %d\\n\", __liqMs)\n"
        "}\n"
    )

    return "package main\n\n" + import_block + "\n" + transformed.lstrip("\r\n") + go_harness


_ELIGIBILITY_TABLE: Dict[str, Callable[[str], Tuple[bool, str]]] = {
    "javascript": _check_js_eligibility,
    "typescript": _check_ts_eligibility,
    "java": _check_java_eligibility,
    "cpp": _check_cpp_eligibility,
    "go": _check_go_eligibility,
}

_WRAPPER_TABLE: Dict[str, Callable[[str, str], Optional[str]]] = {
    "javascript": _wrap_javascript,
    "typescript": _wrap_typescript,
    "java": _wrap_java,
    "cpp": _wrap_cpp,
    "go": _wrap_go,
}


def check_batch_eligibility(user_code: str, canonical_lang: str) -> Tuple[bool, str]:
    """Checks whether user source can be safely wrapped into a single-trip batch runner."""
    checker = _ELIGIBILITY_TABLE.get(canonical_lang)
    if checker is None:
        return False, f"No single-trip batcher for '{canonical_lang}'."
    return checker(user_code)


def build_batched_program(
    user_code: str,
    canonical_lang: str,
    token: Optional[str] = None,
) -> Tuple[Optional[str], str, str]:
    """
    Returns (wrapped_source, token, ineligible_reason).
    If wrapped_source is None, the caller should log a warning and fall back to per-test runs.
    """
    ok, reason = check_batch_eligibility(user_code, canonical_lang)
    if not ok:
        return None, "", reason

    run_token = token or secrets.token_hex(8)
    builder = _WRAPPER_TABLE.get(canonical_lang)
    if builder is None:
        return None, "", f"Missing batch builder for '{canonical_lang}'."
    wrapped = builder(user_code, run_token)
    if not wrapped:
        return None, "", f"Could not construct batch wrapper for '{canonical_lang}'."
    return wrapped, run_token, ""


def parse_batched_stdout(
    *,
    raw_res: Dict[str, Any],
    test_cases: List[Dict[str, Any]],
    token: str,
    execution_mode: str,
    sanitize_err_fn: Callable[[Optional[str]], str],
    format_failure_fn: Callable[[int, int, str, str, str], str],
) -> Dict[str, Any]:
    """
    Parses sentinel records from a single batched multi-language execution.
    Handles mixed pass/fail accuracy, forged stdout immunity, and partial crashes / early exits.
    """
    run_info = raw_res.get("run", {}) or {}
    stdout = str(run_info.get("stdout", "") or "")
    stderr = sanitize_err_fn(run_info.get("stderr", "") or "")

    rec_prefix = f"__LIQ_REC_{token}__ "
    done_prefix = f"__LIQ_DONE_{token}__ "

    records: Dict[int, Dict[str, Any]] = {}
    parsed_runtime_ms: Optional[int] = None

    for line in stdout.splitlines():
        if line.startswith(rec_prefix):
            raw_json = line[len(rec_prefix) :].strip()
            try:
                rec = json.loads(raw_json)
                idx = int(rec.get("idx", -1))
                if 0 <= idx < len(test_cases) and idx not in records:
                    records[idx] = rec
            except Exception:
                continue
        elif line.startswith(done_prefix):
            ms_str = line[len(done_prefix) :].strip()
            try:
                parsed_runtime_ms = max(1, int(ms_str))
            except Exception:
                pass

    wall_time = run_info.get("wall_time")
    runtime_ms = parsed_runtime_ms or (int(wall_time) if isinstance(wall_time, (int, float)) else 1)

    exit_code = run_info.get("code", 0)
    signal = run_info.get("signal")
    run_status = run_info.get("status")

    def _incomplete_reason() -> str:
        if (
            run_status == "TO"
            or signal in ("SIGKILL", "SIGTERM", 9, 15)
            or exit_code == 124
            or "timed out" in stderr.lower()
        ):
            return "Time Limit Exceeded before completing this test case."
        if run_status == "OL":
            return "Output Limit Exceeded before completing this test case."
        if signal == "SIGOM" or exit_code == 137 or "memory limit exceeded" in stderr.lower():
            return "Memory Limit Exceeded before completing this test case."
        if exit_code not in (0, None) or run_status in ("RE", "SG", "XX"):
            return f"Process crashed unexpectedly{': ' + stderr if stderr else '.'}"
        return f"Process terminated early (e.g., exit(0)) before completing this test case{': ' + stderr if stderr else '.'}"

    test_verdicts: List[Dict[str, Any]] = []
    first_failure_msg: Optional[str] = None
    missing_reason = _incomplete_reason()

    for idx, tc in enumerate(test_cases):
        rec = records.get(idx)
        if rec is None:
            test_verdicts.append({
                "test_case": idx + 1,
                "passed": False,
                "status": "incomplete",
            })
            if first_failure_msg is None:
                first_failure_msg = f"Runtime Error on Test Case {idx + 1}/{len(test_cases)}:\n{missing_reason}"
            continue

        if not bool(rec.get("ok")):
            clean_err = sanitize_err_fn(str(rec.get("err") or "Unhandled runtime error"))
            test_verdicts.append({
                "test_case": idx + 1,
                "passed": False,
                "status": "runtime_error",
            })
            if first_failure_msg is None:
                first_failure_msg = f"Runtime Error on Test Case {idx + 1}:\n{clean_err}"
            continue

        actual_output = str(rec.get("out", "")).strip()[:2000]
        expected_output = str(tc.get("expected_output", "")).strip()[:2000]
        if actual_output != expected_output:
            test_verdicts.append({
                "test_case": idx + 1,
                "passed": False,
                "status": "wrong_answer",
            })
            if first_failure_msg is None:
                test_input = str(tc.get("input", ""))[:500]
                first_failure_msg = format_failure_fn(
                    idx + 1,
                    len(test_cases),
                    test_input,
                    expected_output,
                    actual_output,
                )
        else:
            test_verdicts.append({
                "test_case": idx + 1,
                "passed": True,
                "status": "passed",
            })

    if first_failure_msg is not None:
        return {
            "passed": False,
            "message": first_failure_msg,
            "runtime_ms": max(1, runtime_ms),
            "execution_mode": execution_mode,
            "test_verdicts": test_verdicts,
        }

    return {
        "passed": True,
        "message": f"All {len(test_cases)} test assertions cleared!",
        "runtime_ms": max(1, runtime_ms),
        "execution_mode": execution_mode,
        "test_verdicts": test_verdicts,
    }
