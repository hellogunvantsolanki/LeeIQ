import logging
import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import sentry_sdk
except ImportError:
    sentry_sdk = None  # type: ignore[assignment]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

APP_TITLE = "LeeIQ API"
APP_VERSION = "1.6.2"
DB_PATH = "problems.db"

_IGNORED_SENTRY_HTTP_STATUSES = frozenset((400, 401, 403, 404, 422))
_SENSITIVE_HEADER_KEYS = frozenset(("authorization", "cookie", "x-api-key", "x-goog-api-key"))

# Rate-limit & quota constants (defaults; live execution cooldowns also honor .env overrides)
_RUN_MIN_INTERVAL_SEC = 2.0
_RUN_MAX_PER_MIN = 25

_AI_MIN_INTERVAL_SEC = 4.0
_AI_MAX_PER_MIN = 12

_AI_LIVE_USER_MAX_PER_MIN = 5
_AI_LIVE_WINDOW_SEC = 86400.0
_AI_LIVE_USER_DAILY_LIMIT = 10
_AI_LIVE_GLOBAL_DAILY_LIMIT = 0

_HINT_MIN_INTERVAL_SEC = 1.5
_HINT_MAX_PER_MIN = 20

_REVIEW_MIN_INTERVAL_SEC = 2.0
_REVIEW_MAX_PER_MIN = 15

_SUBMIT_MIN_INTERVAL_SEC = 4.0
_SUBMIT_MAX_PER_MIN = 15

_PUBLIC_PROFILE_MIN_INTERVAL_SEC = 0.0
_PUBLIC_PROFILE_MAX_PER_MIN = 60

# Cache & anti-cheat bounds
_SOLVE_START_MAX_SIZE = 5000
_DEFAULT_NO_BONUS_SECONDS = 60
_MAX_SOLVE_ELAPSED_SECONDS = 3600

_AI_POOL_MIN_BUFFER = 10
_AI_CACHE_MAX_SIZE = 200
_CATEGORIES_CACHE_TTL = 60.0

_PRODUCTION_CORS_ORIGINS = (
    "https://leeiq.com",
    "https://www.leeiq.com",
)
_DEV_CORS_ORIGINS = (
    "http://127.0.0.1:5500",
    "http://localhost:5500",
)

logger = logging.getLogger(__name__)


def _sentry_before_send(event: Dict[str, Any], hint: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Drops routine client HTTP errors and strips sensitive auth/API-key headers."""
    exc_info = hint.get("exc_info") if isinstance(hint, dict) else None
    if exc_info and len(exc_info) >= 2 and exc_info[1] is not None:
        exc_val = exc_info[1]
        if isinstance(exc_val, (HTTPException, StarletteHTTPException)):
            if getattr(exc_val, "status_code", None) in _IGNORED_SENTRY_HTTP_STATUSES:
                return None

    status_code = (
        event.get("contexts", {}).get("response", {}).get("status_code")
        if isinstance(event, dict)
        else None
    )
    if status_code in _IGNORED_SENTRY_HTTP_STATUSES:
        return None

    req_data = event.get("request") if isinstance(event, dict) else None
    if isinstance(req_data, dict):
        req_data.pop("data", None)
        headers = req_data.get("headers")
        if isinstance(headers, dict):
            for hk in list(headers.keys()):
                if str(hk).lower() in _SENSITIVE_HEADER_KEYS:
                    headers[hk] = "[Filtered]"
    return event


def init_sentry() -> None:
    """Initializes Sentry error reporting with PII/header scrubbing when SENTRY_DSN is set."""
    sentry_dsn = (os.getenv("SENTRY_DSN") or "").strip()
    if sentry_sdk is not None and sentry_dsn:
        sentry_sdk.init(
            dsn=sentry_dsn,
            environment=(os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "production").strip().lower(),
            traces_sample_rate=0.0,
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "stack_frame_variables": {"mode": "denylist"},
            },
            before_send=_sentry_before_send,
        )


def _get_app_env() -> str:
    return (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()


def _is_production() -> bool:
    return not _is_local_dev_env()


def _is_local_dev_env() -> bool:
    env = _get_app_env()
    if env in ("development", "local"):
        return True
    if env == "production" or os.getenv("RENDER"):
        return False
    return True


def _get_ai_daily_user_cap() -> int:
    raw = (os.getenv("AI_DAILY_USER_CAP") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return _AI_LIVE_USER_DAILY_LIMIT


def _get_ai_daily_global_cap() -> int:
    raw = (os.getenv("AI_DAILY_GLOBAL_CAP") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return _AI_LIVE_GLOBAL_DAILY_LIMIT


def _get_anyio_thread_limit() -> int:
    """Returns ANYIO_THREAD_LIMIT clamped to [40, 200] (default 100)."""
    raw = (os.getenv("ANYIO_THREAD_LIMIT") or "").strip()
    if raw:
        try:
            return min(200, max(40, int(raw)))
        except ValueError:
            pass
    return 100


def _get_submit_cooldown_sec() -> float:
    """Returns per-user /submit-patch cooldown in seconds from SUBMIT_COOLDOWN_SEC (default 4.0)."""
    raw = (os.getenv("SUBMIT_COOLDOWN_SEC") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return _SUBMIT_MIN_INTERVAL_SEC


def _get_run_cooldown_sec() -> float:
    """Returns per-user /run cooldown in seconds from RUN_COOLDOWN_SEC (default 2.0)."""
    raw = (os.getenv("RUN_COOLDOWN_SEC") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return _RUN_MIN_INTERVAL_SEC


def _trust_cf_headers() -> bool:
    """Returns True when CF-Connecting-IP / True-Client-IP should be trusted (default true)."""
    raw = (os.getenv("TRUST_CF_HEADERS") or "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _build_allowed_origins() -> List[str]:
    """Builds the explicit CORS origin allowlist without wildcards."""
    is_dev = _is_local_dev_env()
    origins: List[str] = list(_PRODUCTION_CORS_ORIGINS)
    if is_dev:
        origins.extend(_DEV_CORS_ORIGINS)

    raw_extra = os.getenv("CORS_ORIGINS", "")
    for item in raw_extra.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned:
            continue
        if cleaned == "*" or "*" in cleaned:
            logger.warning("Ignoring unsafe wildcard entry in CORS_ORIGINS: %r", item)
            continue
        if cleaned not in origins:
            origins.append(cleaned)
    return origins


IS_PRODUCTION = _is_production()
ALLOWED_ORIGINS = _build_allowed_origins()
DEV_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$" if not IS_PRODUCTION else None


class UTF8JSONResponse(JSONResponse):
    """Default JSON response enforcing explicit UTF-8 charset."""
    media_type = "application/json; charset=utf-8"
