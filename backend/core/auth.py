import logging
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

from database import SupabaseAuthUnavailableError, verify_supabase_token

logger = logging.getLogger(__name__)


def _extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip() or None
    return parts[0].strip() or None


def _require_verified_user(
    authorization: Optional[str],
    missing_detail: str = "Missing access token.",
) -> Tuple[Dict[str, Any], str]:
    """Strictly verifies Supabase JWT and returns (verified_user, raw_token) or raises 401/503."""
    token = _extract_bearer_token(authorization)
    if not token:
        raise HTTPException(status_code=401, detail=missing_detail)
    try:
        user = verify_supabase_token(token)
    except SupabaseAuthUnavailableError:
        raise HTTPException(
            status_code=503,
            detail="Authentication service temporarily unavailable. Please retry.",
        )
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired access token.")
    return user, token


def _get_optional_verified_user(authorization: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Verifies optional JWT when present; returns (None, None) for unauthenticated guests."""
    token = _extract_bearer_token(authorization)
    if not token:
        return None, None
    try:
        user = verify_supabase_token(token)
    except SupabaseAuthUnavailableError as exc:
        logger.warning("Optional auth verification skipped due to Supabase outage: %s", exc)
        return None, None
    if not user:
        return None, None
    return user, token
