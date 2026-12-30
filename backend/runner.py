"""Backwards-compatible facade over backend/sandbox/*."""

import time  # Re-exported so tests patching runner.time affect sandbox.remote

from sandbox.config import (
    LANGUAGE_MAP,
    ONLINECOMPILER_PISTON_URL,
    SandboxUnavailableError,
    _COMPILE_TIMEOUT_SEC,
    _EXEC_TIMEOUT_SEC,
    _MAX_429_RETRIES,
    _MAX_CODE_CHARS,
    _MAX_REMOTE_CONCURRENCY,
    _MAX_STDIN_CHARS,
    _NON_RETRYABLE_HTTP_STATUSES,
    _PYTHON_STDERR_ERROR_MARKERS,
    _SANDBOX_BUSY_MESSAGE,
    _SANDBOX_TOTAL_BUDGET_SEC,
    _SEMAPHORE_WAIT_TIMEOUT,
    _TRANSIENT_BACKOFF_SECONDS,
    _TRANSIENT_EXCEPTIONS,
    _TRANSIENT_HTTP_STATUSES,
    _allow_local_sandbox,
    _env_float,
    _env_int,
    _has_remote_sandbox_config,
    _is_production,
    _resolve_language_config,
    _sanitize_error_text,
    capture_service_exception,
    normalize_language_key,
)
from sandbox.harnesses import (
    _PYTHON_AI_VERIFY_HARNESS,
    _PYTHON_BATCH_HARNESS,
)
from sandbox.judge import (
    _check_container_errors,
    _dispatch_execution,
    _evaluate_non_python_batched,
    _evaluate_non_python_parallel,
    _evaluate_python_batched,
    _format_assertion_failure,
    _format_io_field,
    evaluate_patch,
    run_custom_code,
    verify_ai_problem_in_sandbox,
)
from sandbox.local import (
    _build_safe_env,
    _evaluate_non_python_local_compiled,
    _execute_local_fallback,
    _prepare_local_runtime,
    _resolve_node_ts_cmd,
    _run_prepared_command,
    _set_linux_limits,
)
from sandbox.patch import (
    _ast_node_counter,
    _normalize_code_for_patch_check,
    _normalize_lines,
    _scan_python_comment_cols,
    compute_patch_metrics,
    strip_c_style_comments,
    strip_language_comments,
    strip_python_comments,
    validate_minimal_patch,
)
from sandbox.remote import (
    _REMOTE_SEMAPHORE,
    _SANDBOX_HTTP,
    _compute_retry_delay,
    _execute_remote_piston,
    _sandbox_busy_result,
)
from sandbox.security import (
    BANNED_ATTRS,
    BANNED_CALLS,
    BANNED_MODULES,
    _SQLITE_ATTACH_RE,
    _SQLITE_DANGEROUS_ATTRS,
    _check_python_security,
    _check_python_syntax,
    _validate_sqlite3_ast,
)

__all__ = [
    "BANNED_ATTRS",
    "BANNED_CALLS",
    "BANNED_MODULES",
    "LANGUAGE_MAP",
    "ONLINECOMPILER_PISTON_URL",
    "SandboxUnavailableError",
    "capture_service_exception",
    "compute_patch_metrics",
    "evaluate_patch",
    "normalize_language_key",
    "run_custom_code",
    "strip_c_style_comments",
    "strip_language_comments",
    "strip_python_comments",
    "validate_minimal_patch",
    "verify_ai_problem_in_sandbox",
]
