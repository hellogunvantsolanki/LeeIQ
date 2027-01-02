from concurrent.futures import ThreadPoolExecutor
import json
import logging
import secrets
from typing import Any, Dict, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from multilang_batch import (
    build_batched_program,
    build_batched_stdin,
    is_multilang_batch_enabled,
    parse_batched_stdout,
)
from sandbox.config import (
    LANGUAGE_MAP,
    _MAX_CODE_CHARS,
    _MAX_REMOTE_CONCURRENCY,
    _MAX_STDIN_CHARS,
    _PYTHON_STDERR_ERROR_MARKERS,
    _SANDBOX_BUSY_MESSAGE,
    SandboxUnavailableError,
    _allow_local_sandbox,
    _get_sandbox_per_test_timeout_sec,
    _has_remote_sandbox_config,
    _has_run_tests_config,
    _resolve_language_config,
    _sanitize_error_text,
)
from sandbox.harnesses import _PYTHON_AI_VERIFY_HARNESS, _PYTHON_BATCH_HARNESS
from sandbox.local import _evaluate_non_python_local_compiled, _execute_local_fallback
from sandbox.patch import compute_patch_metrics
from sandbox.remote import _execute_remote_piston, _execute_remote_run_tests
from sandbox.security import _check_python_security, _check_python_syntax

logger = logging.getLogger(__name__)


def _dispatch_execution(
    code_to_run: str,
    stdin_data: str,
    lang_config: Dict[str, str],
    norm_lang: str,
    has_remote_config: bool,
) -> Tuple[Dict[str, Any], str]:
    """Routes execution to remote isolated sandbox; fails closed unless ALLOW_LOCAL_SANDBOX=true (non-prod only)."""
    if has_remote_config:
        raw_res = _execute_remote_piston(code_to_run, stdin_data, lang_config)
        if raw_res.get("error"):
            if _allow_local_sandbox():
                return _execute_local_fallback(code_to_run, stdin_data, norm_lang), "local"
            if raw_res.get("transient"):
                raise SandboxUnavailableError(
                    message=str(
                        raw_res.get("message")
                        or _SANDBOX_BUSY_MESSAGE
                    ),
                    retry_after=int(raw_res.get("retry_after") or 3),
                    upstream_status=int(raw_res.get("status_code") or 503),
                )
            return {
                "error": True,
                "message": str(
                    raw_res.get("message")
                    or "Remote sandbox is temporarily unavailable. Please try again shortly."
                ),
            }, "remote"
        return raw_res, "remote"

    if _allow_local_sandbox():
        return _execute_local_fallback(code_to_run, stdin_data, norm_lang), "local"

    return {
        "error": True,
        "message": "Sandbox unavailable: remote execution key is not configured on the server.",
    }, "remote"


def _check_container_errors(raw_res: Dict[str, Any], tc_label: str) -> Optional[str]:
    """Checks compile errors, timeouts, output limits, and OOM errors from a sandbox response."""
    if raw_res.get("error"):
        return str(raw_res.get("message", "Sandbox execution failed."))

    compile_info = raw_res.get("compile")
    if compile_info and compile_info.get("code", 0) != 0:
        comp_err = _sanitize_error_text(
            compile_info.get("stderr") or compile_info.get("output") or ""
        )
        return f"Compilation Error ({tc_label}):\n{comp_err}"

    run_info = raw_res.get("run", {})
    stderr_output = _sanitize_error_text(run_info.get("stderr", ""))
    exit_code = run_info.get("code", 0)
    signal = run_info.get("signal")
    run_status = run_info.get("status")

    if (
        run_status == "TO"
        or signal in ("SIGKILL", "SIGTERM", 9, 15)
        or exit_code == 124
        or "timed out" in stderr_output.lower()
    ):
        return f"Time Limit Exceeded (3.5s) ({tc_label})."

    if run_status == "OL":
        return f"Output Limit Exceeded ({tc_label}) — too much printed to stdout."

    if signal == "SIGOM" or exit_code == 137 or "Memory Limit Exceeded" in stderr_output:
        return f"Memory Limit Exceeded (128MB) ({tc_label})."

    if exit_code not in (0, None) or run_status in ("RE", "SG", "XX"):
        err_detail = stderr_output or _sanitize_error_text(run_info.get("output", ""))
        return f"Runtime Error ({tc_label}):\n{err_detail}"

    return None


def _format_io_field(label: str, value: Any) -> str:
    """Formats single-line or multi-line test I/O cleanly without escaped \\n or mismatched quotes."""
    text = str(value if value is not None else "").replace("\r\n", "\n").strip("\n")
    if not text:
        return f"{label}: (empty)"
    if "\n" not in text:
        return f"{label}: {text}"
    indented = "\n".join(f"  {line}" for line in text.splitlines())
    return f"{label}:\n{indented}"


def _format_assertion_failure(
    case_num: int,
    total_cases: int,
    tc_input: Any,
    expected: Any,
    actual: Any,
) -> str:
    """Formats assertion failure output cleanly across all languages."""
    return (
        f"Assertion Failed on Test Case {case_num} of {total_cases}\n\n"
        f"{_format_io_field('Input', tc_input)}\n\n"
        f"{_format_io_field('Expected', expected)}\n\n"
        f"{_format_io_field('Received', actual)}"
    )


def verify_ai_problem_in_sandbox(
    buggy_code: str,
    fixed_code: str,
    inputs: List[str],
) -> Dict[str, Any]:
    """
    Verifies an AI-generated Python problem in ONE sandbox call:
    - Both scripts pass syntax & AST security checks.
    - fixed_code succeeds on every input (producing ground-truth expected_output).
    - buggy_code actually fails (wrong answer or runtime error) on at least 1 input.
    """
    if not buggy_code or not fixed_code or not inputs:
        return {"valid": False, "reason": "Missing code or test inputs."}

    for label, code in (("fixed_code", fixed_code), ("buggy_code", buggy_code)):
        syn_err = _check_python_syntax(code)
        if syn_err:
            return {"valid": False, "reason": f"{label} syntax error"}
        safe, msg = _check_python_security(code)
        if not safe:
            return {"valid": False, "reason": f"{label} blocked: {msg}"}

    nonce = secrets.token_hex(16)
    report_token = secrets.token_hex(16)
    start_tag = f"__LIQ_VS_{nonce}__"
    end_tag = f"__LIQ_VE_{nonce}__"

    payload_stdin = json.dumps({
        "start_tag": start_tag,
        "end_tag": end_tag,
        "report_token": report_token,
        "buggy_code": buggy_code,
        "fixed_code": fixed_code,
        "inputs": [str(x) for x in inputs[:4]],
    })

    try:
        raw_res, _ = _dispatch_execution(
            code_to_run=_PYTHON_AI_VERIFY_HARNESS,
            stdin_data=payload_stdin,
            lang_config=LANGUAGE_MAP["python"],
            norm_lang="python",
            has_remote_config=_has_remote_sandbox_config(),
        )
    except SandboxUnavailableError as exc:
        return {"valid": False, "reason": exc.message}

    err = _check_container_errors(raw_res, "AI Verify")
    if err:
        return {"valid": False, "reason": err}

    stdout = str(raw_res.get("run", {}).get("stdout", ""))
    s_idx = stdout.rfind(start_tag)
    e_idx = stdout.find(end_tag, s_idx + len(start_tag)) if s_idx != -1 else -1
    if s_idx == -1 or e_idx == -1:
        return {"valid": False, "reason": "Unreadable verification harness output."}

    try:
        report = json.loads(stdout[s_idx + len(start_tag):e_idx])
    except json.JSONDecodeError:
        return {"valid": False, "reason": "Invalid verification JSON."}

    if not secrets.compare_digest(str(report.get("token") or ""), report_token):
        return {"valid": False, "reason": "Verification token mismatch."}

    if report.get("status") != "ok":
        return {"valid": False, "reason": report.get("status", "verification_failed")}

    return {"valid": True, "test_cases": report.get("tests", [])}


def run_custom_code(
    user_code: str,
    stdin_data: str = "",
    language: str = "python",
) -> Dict[str, Any]:
    """
    Executes user code with arbitrary stdin inside the cloud sandbox for debugging.
    Returns sanitized stdout + stderr without grading.
    """
    code_str = user_code or ""
    stdin_str = stdin_data or ""

    if len(code_str) > _MAX_CODE_CHARS:
        return {
            "ok": False,
            "error_type": "validation",
            "stdout": "",
            "stderr": "Code exceeds maximum size limit (64KB).",
            "runtime_ms": 0,
            "exit_code": 1,
            "execution_mode": "blocked",
        }

    if len(stdin_str) > _MAX_STDIN_CHARS:
        return {
            "ok": False,
            "error_type": "validation",
            "stdout": "",
            "stderr": "Custom input exceeds maximum size limit (32KB).",
            "runtime_ms": 0,
            "exit_code": 1,
            "execution_mode": "blocked",
        }

    norm_lang, lang_config = _resolve_language_config(language)

    if lang_config["language"] == "python":
        syntax_err = _check_python_syntax(code_str)
        if syntax_err:
            return {
                "ok": False,
                "error_type": "syntax_error",
                "stdout": "",
                "stderr": syntax_err,
                "runtime_ms": 0,
                "exit_code": 1,
                "execution_mode": "local_check",
            }

        is_safe, sec_msg = _check_python_security(code_str)
        if not is_safe:
            return {
                "ok": False,
                "error_type": "security",
                "stdout": "",
                "stderr": sec_msg,
                "runtime_ms": 0,
                "exit_code": 1,
                "execution_mode": "blocked",
            }

    raw_res, execution_mode = _dispatch_execution(
        code_to_run=code_str,
        stdin_data=stdin_str,
        lang_config=lang_config,
        norm_lang=norm_lang,
        has_remote_config=_has_remote_sandbox_config(),
    )

    if raw_res.get("error"):
        return {
            "ok": False,
            "error_type": "sandbox",
            "stdout": "",
            "stderr": str(raw_res.get("message", "Sandbox execution failed.")),
            "runtime_ms": 0,
            "exit_code": 1,
            "execution_mode": execution_mode,
        }

    compile_info = raw_res.get("compile")
    if compile_info and compile_info.get("code", 0) != 0:
        comp_err = _sanitize_error_text(
            compile_info.get("stderr") or compile_info.get("output") or ""
        )
        return {
            "ok": False,
            "error_type": "compile_error",
            "stdout": "",
            "stderr": comp_err,
            "runtime_ms": 0,
            "exit_code": int(compile_info.get("code", 1)),
            "execution_mode": execution_mode,
        }

    run_info = raw_res.get("run", {})
    stdout = str(run_info.get("stdout", ""))[:4000]
    stderr = _sanitize_error_text(run_info.get("stderr", ""))
    exit_code = run_info.get("code", 0)
    signal = run_info.get("signal")
    run_status = run_info.get("status")
    wall_time = run_info.get("wall_time")
    runtime_ms = max(1, int(wall_time)) if isinstance(wall_time, (int, float)) else 1

    if (
        run_status == "TO"
        or signal in ("SIGKILL", "SIGTERM", 9, 15)
        or exit_code == 124
        or "timed out" in stderr.lower()
    ):
        return {
            "ok": False,
            "error_type": "timeout",
            "stdout": stdout,
            "stderr": "Time Limit Exceeded (3.5s).",
            "runtime_ms": runtime_ms,
            "exit_code": 124,
            "execution_mode": execution_mode,
        }

    if run_status == "OL":
        return {
            "ok": False,
            "error_type": "output_limit",
            "stdout": stdout,
            "stderr": "Output Limit Exceeded — too much printed to stdout.",
            "runtime_ms": runtime_ms,
            "exit_code": 1,
            "execution_mode": execution_mode,
        }

    if signal == "SIGOM" or exit_code == 137 or "Memory Limit Exceeded" in stderr:
        return {
            "ok": False,
            "error_type": "memory_limit",
            "stdout": stdout,
            "stderr": "Memory Limit Exceeded (128MB).",
            "runtime_ms": runtime_ms,
            "exit_code": 137,
            "execution_mode": execution_mode,
        }

    stderr_has_error = bool(
        stderr and any(marker in stderr for marker in _PYTHON_STDERR_ERROR_MARKERS)
    )

    if exit_code not in (0, None) or run_status in ("RE", "SG", "XX") or stderr_has_error:
        err_detail = (
            stderr
            or _sanitize_error_text(run_info.get("output", ""))
            or f"Exited with code {exit_code}"
        )
        return {
            "ok": False,
            "error_type": "runtime_error",
            "stdout": stdout,
            "stderr": err_detail,
            "runtime_ms": runtime_ms,
            "exit_code": int(exit_code) if isinstance(exit_code, int) and exit_code != 0 else 1,
            "execution_mode": execution_mode,
        }

    return {
        "ok": True,
        "error_type": None,
        "stdout": stdout,
        "stderr": stderr,
        "runtime_ms": runtime_ms,
        "exit_code": 0,
        "execution_mode": execution_mode,
    }


def _evaluate_python_batched(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    lang_config: Dict[str, str],
    norm_lang: str,
    has_remote_config: bool,
) -> Dict[str, Any]:
    """Runs ALL Python test cases in 1 sandbox call using per-run random delimiters."""
    nonce = secrets.token_hex(16)
    report_token = secrets.token_hex(16)
    start_tag = f"__LIQ_BS_{nonce}__"
    end_tag = f"__LIQ_BE_{nonce}__"

    batch_stdin = json.dumps({
        "start_tag": start_tag,
        "end_tag": end_tag,
        "report_token": report_token,
        "code": user_code,
        "tests": [
            {
                "input": str(tc.get("input", "")),
                "expected_output": str(tc.get("expected_output", "")),
            }
            for tc in test_cases
        ],
    })

    raw_res, execution_mode = _dispatch_execution(
        code_to_run=_PYTHON_BATCH_HARNESS,
        stdin_data=batch_stdin,
        lang_config=lang_config,
        norm_lang=norm_lang,
        has_remote_config=has_remote_config,
    )

    container_err = _check_container_errors(raw_res, "Batch Execution")
    if container_err:
        return {"passed": False, "message": container_err}

    run_info = raw_res.get("run", {})
    stdout = str(run_info.get("stdout", ""))

    start_idx = stdout.rfind(start_tag)
    end_idx = stdout.find(end_tag, start_idx + len(start_tag)) if start_idx != -1 else -1

    if start_idx == -1 or end_idx == -1:
        stderr_out = _sanitize_error_text(run_info.get("stderr", ""))
        return {
            "passed": False,
            "message": f"Runtime Error:\n{stderr_out or 'Execution terminated unexpectedly.'}",
        }

    try:
        report = json.loads(stdout[start_idx + len(start_tag):end_idx])
    except json.JSONDecodeError:
        return {"passed": False, "message": "Sandbox returned an unreadable test report."}

    if not secrets.compare_digest(str(report.get("token") or ""), report_token):
        return {"passed": False, "message": "Sandbox report failed integrity verification."}

    status = report.get("status")
    failed_idx = int(report.get("failed_index", 0))

    if status == "runtime_error":
        clean_err = _sanitize_error_text(report.get("stderr", ""))
        return {
            "passed": False,
            "message": f"Runtime Error on Test Case {failed_idx + 1}:\n{clean_err}",
        }

    if status == "wrong_answer":
        tc_input = str(test_cases[failed_idx].get("input", "")) if failed_idx < len(test_cases) else ""
        return {
            "passed": False,
            "message": _format_assertion_failure(
                failed_idx + 1,
                len(test_cases),
                tc_input,
                report.get("expected", ""),
                report.get("actual", ""),
            ),
        }

    if status != "passed":
        return {"passed": False, "message": "Batch execution failed unexpectedly."}

    return {
        "passed": True,
        "message": f"All {len(test_cases)} test assertions cleared!",
        "runtime_ms": max(1, int(report.get("runtime_ms", 1))),
        "execution_mode": execution_mode,
    }


def _evaluate_non_python_parallel(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    lang_config: Dict[str, str],
    norm_lang: str,
    has_remote_config: bool,
) -> Dict[str, Any]:
    """Runs non-Python test cases (compiled once locally or concurrently via remote Piston)."""
    if not has_remote_config and _allow_local_sandbox():
        return _evaluate_non_python_local_compiled(
            user_code=user_code,
            test_cases=test_cases,
            norm_lang=norm_lang,
            check_container_errors_fn=_check_container_errors,
            format_assertion_failure_fn=_format_assertion_failure,
        )

    def _run_one(tc: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        return _dispatch_execution(
            code_to_run=user_code,
            stdin_data=str(tc.get("input", "")),
            lang_config=lang_config,
            norm_lang=norm_lang,
            has_remote_config=has_remote_config,
        )

    max_workers = min(_MAX_REMOTE_CONCURRENCY, len(test_cases))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        results = list(pool.map(_run_one, test_cases))

    total_runtime_ms = 0
    execution_mode = "remote" if has_remote_config else "local"

    for idx, (raw_res, mode) in enumerate(results):
        execution_mode = mode
        container_err = _check_container_errors(raw_res, f"Test Case {idx + 1}")
        if container_err:
            return {"passed": False, "message": container_err}

        run_info = raw_res.get("run", {})
        wall_time = run_info.get("wall_time")
        if isinstance(wall_time, (int, float)):
            total_runtime_ms += int(wall_time)

        actual_output = str(run_info.get("stdout", "")).strip()[:2000]
        expected_output = str(test_cases[idx].get("expected_output", "")).strip()[:2000]

        if actual_output != expected_output:
            test_input = str(test_cases[idx].get("input", ""))[:500]
            return {
                "passed": False,
                "message": _format_assertion_failure(
                    idx + 1,
                    len(test_cases),
                    test_input,
                    expected_output,
                    actual_output,
                ),
            }

    return {
        "passed": True,
        "message": f"All {len(test_cases)} test assertions cleared!",
        "runtime_ms": max(1, total_runtime_ms),
        "execution_mode": execution_mode,
    }


def _evaluate_non_python_batched(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    lang_config: Dict[str, str],
    norm_lang: str,
    has_remote_config: bool,
) -> Dict[str, Any]:
    """
    Compiles once and executes all test cases inside 1 sandbox request with a
    per-run cryptographic sentinel. Falls back cleanly on ineligible templates;
    fast-fails immediately on compiler errors without burning extra quota.
    """
    wrapped_code, run_token, ineligible_reason = build_batched_program(user_code, norm_lang)
    if not wrapped_code:
        logger.warning(
            "Single-trip batching skipped for %s (%s); falling back to per-test execution.",
            norm_lang,
            ineligible_reason or "ineligible template",
        )
        return _evaluate_non_python_parallel(
            user_code=user_code,
            test_cases=test_cases,
            lang_config=lang_config,
            norm_lang=norm_lang,
            has_remote_config=has_remote_config,
        )

    batch_stdin = build_batched_stdin(test_cases)
    raw_res, execution_mode = _dispatch_execution(
        code_to_run=wrapped_code,
        stdin_data=batch_stdin,
        lang_config=lang_config,
        norm_lang=norm_lang,
        has_remote_config=has_remote_config,
    )

    if raw_res.get("error"):
        return {"passed": False, "message": str(raw_res.get("message", "Sandbox execution failed."))}

    compile_info = raw_res.get("compile")
    if compile_info and compile_info.get("code", 0) != 0:
        comp_err = _check_container_errors(raw_res, "Compile")
        return {"passed": False, "message": comp_err or "Compilation failed."}

    return parse_batched_stdout(
        raw_res=raw_res,
        test_cases=test_cases,
        token=run_token,
        execution_mode=execution_mode,
        sanitize_err_fn=_sanitize_error_text,
        format_failure_fn=_format_assertion_failure,
    )


def evaluate_patch(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    language: str = "python",
    starter_code: Optional[str] = None,
) -> Dict[str, Any]:
    if not test_cases:
        return {"passed": False, "message": "No test cases found for verification."}

    if len(user_code or "") > _MAX_CODE_CHARS:
        return {"passed": False, "message": "Code exceeds maximum size limit (64KB)."}

    norm_lang, lang_config = _resolve_language_config(language)

    if lang_config["language"] == "python":
        syntax_err = _check_python_syntax(user_code)
        if syntax_err:
            return {"passed": False, "message": f"Syntax Error:\n{syntax_err}"}

        is_safe, sec_msg = _check_python_security(user_code)
        if not is_safe:
            return {"passed": False, "message": sec_msg}

    has_remote_config = _has_remote_sandbox_config()

    if lang_config["language"] == "python":
        result = _evaluate_python_batched(
            user_code=user_code,
            test_cases=test_cases,
            lang_config=lang_config,
            norm_lang=norm_lang,
            has_remote_config=has_remote_config,
        )
    elif is_multilang_batch_enabled():
        result = _evaluate_non_python_batched(
            user_code=user_code,
            test_cases=test_cases,
            lang_config=lang_config,
            norm_lang=norm_lang,
            has_remote_config=has_remote_config,
        )
    else:
        result = _evaluate_non_python_parallel(
            user_code=user_code,
            test_cases=test_cases,
            lang_config=lang_config,
            norm_lang=norm_lang,
            has_remote_config=has_remote_config,
        )

    if result.get("passed") and starter_code is not None:
        result["patch_metrics"] = compute_patch_metrics(
            starter_code=starter_code,
            user_code=user_code,
            language=norm_lang,
            runtime_ms=int(result.get("runtime_ms", 1)),
        )

    return result


def _map_run_tests_response(
    raw_res: Dict[str, Any],
    test_cases: List[Dict[str, Any]],
    per_test_timeout_sec: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Maps OnlineCompiler.io /api/run-tests/ verdict payloads into LeeIQ's exact
    existing /submit-patch evaluation result dict without ever leaking hidden test
    inputs, expected outputs, actual outputs, or tracebacks.
    """
    if raw_res.get("error"):
        return {
            "passed": False,
            "message": str(raw_res.get("message") or "Remote sandbox is temporarily unavailable. Please try again shortly."),
        }

    total_expected = len(test_cases)
    overall_verdict = str(raw_res.get("verdict") or "").strip().lower()
    tests_out = raw_res.get("tests") if isinstance(raw_res.get("tests"), list) else []
    passed_count = int(raw_res.get("passed") or 0)
    total_reported = int(raw_res.get("total") or total_expected)
    eff_limit = (
        per_test_timeout_sec
        if per_test_timeout_sec is not None
        else _get_sandbox_per_test_timeout_sec()
    )

    if overall_verdict == "compilation_error" or raw_res.get("compile_error"):
        raw_comp = raw_res.get("compile_error")
        if not raw_comp and tests_out and isinstance(tests_out[0], dict):
            raw_comp = tests_out[0].get("error") or tests_out[0].get("output") or ""
        return {
            "passed": False,
            "message": f"Compilation Error:\n{_sanitize_error_text(raw_comp or 'Compilation failed.')}",
        }

    # Sum per-test reported times (in seconds) across non-hidden tests that report time
    total_ms = 0.0
    for item in tests_out:
        if isinstance(item, dict) and item.get("time") is not None:
            try:
                total_ms += float(item["time"]) * 1000.0
            except (TypeError, ValueError):
                pass
    runtime_ms = max(1, int(round(total_ms))) if total_ms > 0 else 1

    if overall_verdict == "accepted" and passed_count == total_reported and total_reported == total_expected:
        return {
            "passed": True,
            "message": f"All {total_expected} test assertions cleared!",
            "runtime_ms": runtime_ms,
            "execution_mode": "remote",
        }

    # Find the first failing test case (never expose details for hidden tests)
    fail_idx: Optional[int] = None
    fail_item: Dict[str, Any] = {}
    for idx, item in enumerate(tests_out):
        if not isinstance(item, dict):
            continue
        item_verdict = str(item.get("verdict") or "").strip().lower()
        if item_verdict != "accepted":
            fail_idx = idx
            fail_item = item
            break

    if fail_idx is None:
        return {
            "passed": False,
            "message": f"Patch failed verification ({passed_count}/{total_expected} tests passed).",
        }

    fail_verdict = str(fail_item.get("verdict") or overall_verdict or "runtime_error").strip().lower()
    is_hidden = bool(fail_item.get("hidden", fail_idx > 0)) or fail_idx > 0
    case_num = fail_idx + 1

    if fail_verdict == "time_limit_exceeded":
        label = f"Hidden Test Case {case_num}" if is_hidden else f"Test Case {case_num}"
        return {"passed": False, "message": f"Time Limit Exceeded ({eff_limit:g}s) ({label})."}

    if fail_verdict == "memory_limit_exceeded":
        label = f"Hidden Test Case {case_num}" if is_hidden else f"Test Case {case_num}"
        return {"passed": False, "message": f"Memory Limit Exceeded ({label})."}

    if fail_verdict == "output_limit_exceeded":
        label = f"Hidden Test Case {case_num}" if is_hidden else f"Test Case {case_num}"
        return {"passed": False, "message": f"Output Limit Exceeded ({label}) — too much printed to stdout."}

    if is_hidden:
        if fail_verdict == "wrong_answer":
            return {
                "passed": False,
                "message": f"Assertion Failed on Hidden Test Case {case_num} of {total_expected}",
            }
        return {
            "passed": False,
            "message": f"Runtime Error on Hidden Test Case {case_num} of {total_expected}.",
        }

    # Visible sample test (#1) only — safe to show sample input, expected, actual, or stderr
    if fail_verdict == "wrong_answer":
        sample_tc = test_cases[fail_idx] if fail_idx < total_expected else {}
        return {
            "passed": False,
            "message": _format_assertion_failure(
                case_num,
                total_expected,
                str(sample_tc.get("input", "")),
                str(sample_tc.get("expected_output", "")).strip(),
                str(fail_item.get("output") or "").strip()[:2000],
            ),
        }

    err_detail = _sanitize_error_text(fail_item.get("error") or fail_item.get("output") or "")
    return {
        "passed": False,
        "message": f"Runtime Error on Test Case {case_num}:\n{err_detail or 'Execution terminated unexpectedly.'}",
    }


async def evaluate_patch_async(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    language: str = "python",
    starter_code: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Async single-request grader backed by OnlineCompiler.io POST /api/run-tests/.
    Falls back to sync evaluate_patch() in a worker thread when running offline/local dev
    without OnlineCompiler run-tests configured.
    """
    if not test_cases:
        return {"passed": False, "message": "No test cases found for verification."}

    if len(user_code or "") > _MAX_CODE_CHARS:
        return {"passed": False, "message": "Code exceeds maximum size limit (64KB)."}

    norm_lang, lang_config = _resolve_language_config(language)

    if lang_config["language"] == "python":
        syntax_err = _check_python_syntax(user_code)
        if syntax_err:
            return {"passed": False, "message": f"Syntax Error:\n{syntax_err}"}

        is_safe, sec_msg = _check_python_security(user_code)
        if not is_safe:
            return {"passed": False, "message": sec_msg}

    if not _has_run_tests_config():
        return await run_in_threadpool(
            evaluate_patch,
            user_code=user_code,
            test_cases=test_cases,
            language=norm_lang,
            starter_code=starter_code,
        )

    per_test_timeout = _get_sandbox_per_test_timeout_sec()
    raw_res = await _execute_remote_run_tests(
        code_to_run=user_code,
        test_cases=test_cases,
        lang_config=lang_config,
        per_test_timeout_sec=per_test_timeout,
    )

    if raw_res.get("error"):
        if _allow_local_sandbox():
            return await run_in_threadpool(
                evaluate_patch,
                user_code=user_code,
                test_cases=test_cases,
                language=norm_lang,
                starter_code=starter_code,
            )
        if raw_res.get("transient"):
            raise SandboxUnavailableError(
                message=str(raw_res.get("message") or _SANDBOX_BUSY_MESSAGE),
                retry_after=int(raw_res.get("retry_after") or 3),
                upstream_status=int(raw_res.get("status_code") or 503),
            )
        return {
            "passed": False,
            "message": str(
                raw_res.get("message")
                or "Remote sandbox is temporarily unavailable. Please try again shortly."
            ),
        }

    result = _map_run_tests_response(
        raw_res=raw_res,
        test_cases=test_cases,
        per_test_timeout_sec=per_test_timeout,
    )
    if result.get("passed") and starter_code is not None:
        result["patch_metrics"] = compute_patch_metrics(
            starter_code=starter_code,
            user_code=user_code,
            language=norm_lang,
            runtime_ms=int(result.get("runtime_ms", 1)),
        )
    return result
