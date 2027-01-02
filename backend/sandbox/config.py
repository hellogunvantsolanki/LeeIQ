import os
import re
from typing import Any, Dict, Optional, Tuple

import httpx

try:
    import sentry_sdk
except ImportError:
    sentry_sdk = None  # type: ignore[assignment]

# Ensure .env is loaded even if sandbox modules are imported before main.py calls load_dotenv()
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def capture_service_exception(exc: BaseException, service: str, **tags: Any) -> None:
    """Reports external dependency exceptions to Sentry with safe non-PII tags."""
    if sentry_sdk is None:
        return
    try:
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("service", service)
            for k, v in tags.items():
                if v is not None:
                    scope.set_tag(str(k), str(v))
            sentry_sdk.capture_exception(exc)
    except Exception:
        pass


# Remote execution endpoints (OnlineCompiler.io)
ONLINECOMPILER_PISTON_URL = "https://api.onlinecompiler.io/api/v2/piston/execute"
ONLINECOMPILER_RUN_TESTS_URL = "https://api.onlinecompiler.io/api/run-tests/"

# Input/code size caps for /run-code and /submit-patch safety
_MAX_CODE_CHARS = 65536
_MAX_STDIN_CHARS = 32768

# Regex patterns to scrub internal container/host filesystem paths from tracebacks (Bug #5)
_WIN_PATH_RE = re.compile(r'[A-Za-z]:\\[^\n"<>]*?([^\\/\n"<>]+\.(?:py|js|go|cpp))')
_UNIX_PATH_RE = re.compile(
    r'/(?:tmp|var|piston|app|home|root|usr|opt|etc)[^\n"<>]*?/([^/\n"<>]+\.(?:py|js|go|cpp))'
)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.5) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _get_max_remote_concurrency() -> int:
    return _env_int("MAX_REMOTE_CONCURRENCY", default=4, minimum=1)


def _get_semaphore_wait_timeout() -> float:
    return _env_float("SANDBOX_QUEUE_TIMEOUT", default=10.0, minimum=1.0)


def _get_sandbox_total_budget_sec() -> float:
    return _env_float("SANDBOX_TOTAL_BUDGET_SEC", default=10.0, minimum=1.0)


def _get_sandbox_per_test_timeout_sec() -> float:
    return _env_float("SANDBOX_PER_TEST_TIMEOUT_SEC", default=2.0, minimum=0.5)


def _get_sandbox_checker() -> str:
    raw = os.getenv("SANDBOX_CHECKER", "tokens").strip().lower()
    if raw in ("tokens", "trim", "exact", "float", "rows", "table", "table_ordered"):
        return raw
    return "tokens"


def _get_run_tests_url() -> str:
    custom = os.getenv("ONLINECOMPILER_RUN_TESTS_URL", "").strip()
    return custom or ONLINECOMPILER_RUN_TESTS_URL


# Stage 1 Concurrency Gate: matches OnlineCompiler's concurrent limit (4 Free / 8 Starter via .env).
_MAX_REMOTE_CONCURRENCY = _get_max_remote_concurrency()
_SEMAPHORE_WAIT_TIMEOUT = _get_semaphore_wait_timeout()
_SANDBOX_TOTAL_BUDGET_SEC = _get_sandbox_total_budget_sec()
SANDBOX_PER_TEST_TIMEOUT_SEC = _get_sandbox_per_test_timeout_sec()
_MAX_429_RETRIES = 2
_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
_NON_RETRYABLE_HTTP_STATUSES = frozenset({400, 401, 403, 409, 413, 422})
_TRANSIENT_BACKOFF_SECONDS = (1.0, 2.0)
_TRANSIENT_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    TimeoutError,
    ConnectionError,
)
_SANDBOX_BUSY_MESSAGE = "Sandbox is temporarily busy — click Run again in a few seconds."


class SandboxUnavailableError(RuntimeError):
    """Raised when the remote code runner fails after transient retries or queue saturation."""

    def __init__(
        self,
        message: str = _SANDBOX_BUSY_MESSAGE,
        retry_after: int = 3,
        error: str = "sandbox_busy",
        upstream_status: int = 503,
    ) -> None:
        super().__init__(message)
        self.error = error
        self.message = message
        self.retry_after = retry_after
        self.upstream_status = upstream_status


# Supported language configurations (compiler IDs verified against api.onlinecompiler.io/api/compilers/)
LANGUAGE_MAP: Dict[str, Dict[str, str]] = {
    "python": {"language": "python", "canonical": "python", "compiler": "python-3.14", "version": "*", "ext": "py", "filename": "solution.py", "monaco": "python"},
    "python3": {"language": "python", "canonical": "python", "compiler": "python-3.14", "version": "*", "ext": "py", "filename": "solution.py", "monaco": "python"},
    "java": {"language": "java", "canonical": "java", "compiler": "openjdk-25", "version": "*", "ext": "java", "filename": "Solution.java", "monaco": "java"},
    "cpp": {"language": "c++", "canonical": "cpp", "compiler": "g++-15-cpp20", "version": "*", "ext": "cpp", "filename": "solution.cpp", "monaco": "cpp"},
    "c++": {"language": "c++", "canonical": "cpp", "compiler": "g++-15-cpp20", "version": "*", "ext": "cpp", "filename": "solution.cpp", "monaco": "cpp"},
    "javascript": {"language": "javascript", "canonical": "javascript", "compiler": "nodejs-24", "version": "*", "ext": "js", "filename": "solution.js", "monaco": "javascript"},
    "js": {"language": "javascript", "canonical": "javascript", "compiler": "nodejs-24", "version": "*", "ext": "js", "filename": "solution.js", "monaco": "javascript"},
    "typescript": {"language": "typescript", "canonical": "typescript", "compiler": "typescript-deno", "version": "*", "ext": "ts", "filename": "solution.ts", "monaco": "typescript"},
    "ts": {"language": "typescript", "canonical": "typescript", "compiler": "typescript-deno", "version": "*", "ext": "ts", "filename": "solution.ts", "monaco": "typescript"},
    "go": {"language": "go", "canonical": "go", "compiler": "go-1.26", "version": "*", "ext": "go", "filename": "solution.go", "monaco": "go"},
    "golang": {"language": "go", "canonical": "go", "compiler": "go-1.26", "version": "*", "ext": "go", "filename": "solution.go", "monaco": "go"},
}

_COMPILE_TIMEOUT_SEC = 10
_EXEC_TIMEOUT_SEC = 3

_PYTHON_STDERR_ERROR_MARKERS = (
    "Traceback (most recent call last)",
    "SyntaxError:",
    "IndentationError:",
    "TabError:",
    "NameError:",
    "TypeError:",
    "ValueError:",
    "IndexError:",
    "KeyError:",
    "ZeroDivisionError:",
    "AttributeError:",
    "RuntimeError:",
    "RecursionError:",
    "ImportError:",
    "ModuleNotFoundError:",
)


def normalize_language_key(language: Optional[str]) -> str:
    """Normalizes aliases ('py', 'js', 'ts', 'c++', 'golang') to canonical keys."""
    raw = (language or "python").lower().strip() or "python"
    if raw == "py":
        raw = "python"
    cfg = LANGUAGE_MAP.get(raw)
    if cfg is not None:
        return cfg["canonical"]
    return raw


def _resolve_language_config(language: Optional[str]) -> Tuple[str, Dict[str, str]]:
    """Resolves a requested language to LANGUAGE_MAP or raises ValueError when unsupported."""
    norm_lang = (language or "python").lower().strip() or "python"
    if norm_lang == "py":
        norm_lang = "python"
    lang_config = LANGUAGE_MAP.get(norm_lang)
    if lang_config is None:
        raise ValueError(
            f"Unsupported language '{norm_lang}'. Supported languages: python, java, cpp, javascript, typescript, go."
        )
    return lang_config["canonical"], lang_config


def _is_production() -> bool:
    """Returns True when running in production (e.g., Render/EC2 with ENVIRONMENT=production)."""
    return os.getenv("ENVIRONMENT", "").strip().lower() in ("production", "prod")


def _allow_local_sandbox() -> bool:
    """
    Fail-closed guard (Bug #1A): local subprocess execution is ALWAYS disabled in production,
    even if DOCKER_MULTI_RUNTIME or ALLOW_LOCAL_SANDBOX is set. In non-production dev/tests,
    opt in explicitly via ALLOW_LOCAL_SANDBOX=true or DOCKER_MULTI_RUNTIME=true.
    """
    if _is_production():
        return False
    if os.getenv("DOCKER_MULTI_RUNTIME", "").strip().lower() in ("1", "true", "yes"):
        return True
    return os.getenv("ALLOW_LOCAL_SANDBOX", "").strip().lower() in ("1", "true", "yes")


def _has_remote_sandbox_config() -> bool:
    return bool(
        os.getenv("ONLINECOMPILER_API_KEY", "").strip()
        or os.getenv("PISTON_API_KEY", "").strip()
        or os.getenv("PISTON_API_URL", "").strip()
    )


def _has_run_tests_config() -> bool:
    """True when OnlineCompiler /api/run-tests/ can be used (API key or explicit run-tests URL)."""
    return bool(
        os.getenv("ONLINECOMPILER_API_KEY", "").strip()
        or os.getenv("ONLINECOMPILER_RUN_TESTS_URL", "").strip()
    )


def _sanitize_error_text(text: Any, max_len: int = 3000) -> str:
    """Scrubs host/container filesystem paths while keeping useful Python tracebacks (Bug #5)."""
    if not text:
        return ""
    cleaned = str(text).replace("\r\n", "\n")
    cleaned = _WIN_PATH_RE.sub(r"\1", cleaned)
    cleaned = _UNIX_PATH_RE.sub(r"\1", cleaned)
    return cleaned.strip()[:max_len]
