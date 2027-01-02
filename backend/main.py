from contextlib import asynccontextmanager
from datetime import timedelta
import logging
import time

import anyio
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from core.config import (
    ALLOWED_ORIGINS,
    APP_TITLE,
    APP_VERSION,
    DEV_ORIGIN_REGEX,
    IS_PRODUCTION,
    UTF8JSONResponse,
    _PUBLIC_PROFILE_MAX_PER_MIN,
    _get_ai_daily_global_cap,
    _get_ai_daily_user_cap,
    _get_anyio_thread_limit,
    init_sentry,
)
from core.problems import _strip_python_comments, ensure_db_indexes
from core.rate_limit import _get_client_ip
from core.state import (
    _AI_CACHE_LOCK,
    _AI_LIVE_DAILY_BUCKETS,
    _AI_LIVE_GLOBAL_BUCKET,
    _AI_LIVE_LOCK,
    _AI_LIVE_USER_MIN_BUCKETS,
    _AI_LIVE_USER_MIN_LOCK,
    _AI_RATE_BUCKETS,
    _AI_RATE_LOCK,
    _AI_REFILL_LOCK,
    _HINT_RATE_BUCKETS,
    _HINT_RATE_LOCK,
    _PUBLIC_PROFILE_RATE_BUCKETS,
    _PUBLIC_PROFILE_RATE_LOCK,
    _REVIEW_RATE_BUCKETS,
    _REVIEW_RATE_LOCK,
    _RUN_RATE_BUCKETS,
    _RUN_RATE_LOCK,
    _SOLVE_START_LOCK,
    _SUBMIT_RATE_BUCKETS,
    _SUBMIT_RATE_LOCK,
    _ai_problems_cache,
    _cache_ai_problem,
    _categories_cache,
    _categories_cache_ts,
    _get_cached_ai_problem,
    _solve_start_times,
)
from ai_generator import GeminiQuotaExhaustedError
from database import init_db, validate_production_supabase_env
from routers import ai_sandbox, catalog, execution, health, profiles
from runner import SandboxUnavailableError, close_async_sandbox_client

init_sentry()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Configures threadpool & validates prod env, then initializes runtime SQLite DB & indexes."""
    anyio.to_thread.current_default_thread_limiter().total_tokens = _get_anyio_thread_limit()
    validate_production_supabase_env()
    init_db()
    ensure_db_indexes()
    try:
        yield
    finally:
        await close_async_sandbox_client()


app = FastAPI(
    title=APP_TITLE,
    version=APP_VERSION,
    default_response_class=UTF8JSONResponse,
    lifespan=lifespan,
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=DEV_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
    expose_headers=["Retry-After"],
)


@app.exception_handler(SandboxUnavailableError)
async def sandbox_unavailable_handler(request: Request, exc: SandboxUnavailableError):
    """Returns a clean structured 503 JSON payload when the remote sandbox exhausts retries."""
    return UTF8JSONResponse(
        status_code=503,
        content={
            "error": exc.error,
            "message": exc.message,
            "retry_after": exc.retry_after,
        },
        headers={"Retry-After": str(exc.retry_after)},
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Never expose raw Python tracebacks, file paths, or secrets on unhandled exceptions."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return UTF8JSONResponse(
        status_code=500,
        content={"detail": "Internal server error."},
    )


@app.middleware("http")
async def ensure_utf8_charset(request: Request, call_next):
    """Ensures JSON, text, HTML, and SVG HTTP responses explicitly specify charset=utf-8."""
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    lower_ct = content_type.lower()
    if (
        content_type
        and "charset=" not in lower_ct
        and (
            lower_ct.startswith("text/")
            or lower_ct.startswith("application/json")
            or lower_ct.startswith("image/svg+xml")
        )
    ):
        response.headers["content-type"] = f"{content_type}; charset=utf-8"
    return response


app.include_router(health.router)
app.include_router(catalog.router)
app.include_router(ai_sandbox.router)
app.include_router(execution.router)
app.include_router(profiles.router)
