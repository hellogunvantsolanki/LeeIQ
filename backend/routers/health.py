from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response

from core.config import APP_VERSION

router = APIRouter()


@router.get("/")
def root():
    return {
        "status": "OK",
        "service": "LeeIQ Engine",
        "version": APP_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@router.api_route("/health", methods=["GET", "HEAD"])
async def health_check(request: Request):
    """Lightweight unauthenticated async health probe (<10ms, zero DB calls, never waits on threadpool)."""
    if request.method == "HEAD":
        return Response(status_code=200)
    return {"status": "OK"}
