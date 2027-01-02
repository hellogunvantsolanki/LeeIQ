from collections import deque
from datetime import datetime, timezone
import ipaddress
import math
import threading
import time
from typing import Deque, Dict, Optional, Tuple

from fastapi import HTTPException, Request

from core.config import (
    _AI_LIVE_WINDOW_SEC,
    _get_ai_daily_global_cap,
    _get_ai_daily_user_cap,
    _trust_cf_headers,
)
from core.state import (
    _AI_LIVE_DAILY_BUCKETS,
    _AI_LIVE_GLOBAL_BUCKET,
    _AI_LIVE_LOCK,
)

_INTERNAL_PROXY_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _parse_valid_ip(raw_val: Optional[str]) -> Optional[ipaddress._BaseAddress]:
    """Parses and validates an IPv4/IPv6 string (stripping whitespace/ports), returning None if invalid."""
    if not raw_val or not isinstance(raw_val, str):
        return None
    candidate = raw_val.strip()
    if not candidate or len(candidate) > 128:
        return None
    if candidate.startswith("["):
        end_bracket = candidate.find("]")
        if end_bracket == -1:
            return None
        candidate = candidate[1:end_bracket]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_internal_proxy_ip(ip_obj: ipaddress._BaseAddress) -> bool:
    return (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or any(ip_obj in net for net in _INTERNAL_PROXY_NETWORKS)
    )


def _get_client_ip(request: Request) -> str:
    """
    Extracts and validates the real visitor IP behind Cloudflare + reverse proxy:
    1. CF-Connecting-IP (Cloudflare edge header)
    2. True-Client-IP
    3. X-Forwarded-For (right-to-left first valid non-internal IP, else last valid IP)
    4. request.client.host
    """
    if _trust_cf_headers():
        for header_name in ("cf-connecting-ip", "true-client-ip"):
            parsed = _parse_valid_ip(request.headers.get(header_name))
            if parsed is not None:
                return str(parsed)

    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        valid_hops = []
        for part in forwarded.split(","):
            parsed = _parse_valid_ip(part)
            if parsed is not None:
                valid_hops.append(parsed)
        for hop in reversed(valid_hops):
            if not _is_internal_proxy_ip(hop):
                return str(hop)
        if valid_hops:
            return str(valid_hops[-1])

    client_host = request.client.host if request.client else None
    parsed_host = _parse_valid_ip(client_host)
    if parsed_host is not None:
        return str(parsed_host)
    return (client_host or "unknown").strip()[:64] or "unknown"


_BUCKET_PRUNE_INTERVAL_SEC = 60.0
_BUCKET_PRUNE_SOFT_LIMIT = 1000
_BUCKET_LAST_PRUNED: Dict[int, float] = {}


def _check_bucket_rate_limit(
    lock: threading.Lock,
    buckets: Dict[str, Deque[float]],
    client_ip: str,
    min_interval: float,
    max_per_min: int,
    wait_msg: str,
    cap_msg: str,
) -> None:
    """
    Enforces a sliding-window per-minute cap and minimum cooldown interval per actor key
    (authenticated `u:<user_id>` or fallback `ip:<client_ip>`).
    Periodically prunes expired entries so memory stays bounded under sustained traffic.
    """
    now = time.monotonic()
    bucket_id = id(buckets)
    stale_after = max(120.0, min_interval * 2.0)
    with lock:
        last_pruned = _BUCKET_LAST_PRUNED.get(bucket_id, 0.0)
        if len(buckets) > _BUCKET_PRUNE_SOFT_LIMIT or (now - last_pruned) >= _BUCKET_PRUNE_INTERVAL_SEC:
            stale = [key for key, dq in buckets.items() if not dq or (now - dq[-1]) > stale_after]
            for key in stale:
                buckets.pop(key, None)
            _BUCKET_LAST_PRUNED[bucket_id] = now

        bucket = buckets.setdefault(client_ip, deque())
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()

        if bucket and min_interval > 0 and (now - bucket[-1]) < min_interval:
            retry_after = max(1, math.ceil(min_interval - (now - bucket[-1])))
            raise HTTPException(
                status_code=429,
                detail=wait_msg,
                headers={"Retry-After": str(retry_after)},
            )

        if len(bucket) >= max_per_min:
            retry_after = max(1, math.ceil(60.0 - (now - bucket[0])))
            raise HTTPException(
                status_code=429,
                detail=cap_msg,
                headers={"Retry-After": str(retry_after)},
            )

        bucket.append(now)


def _check_live_ai_quota(client_ip: str, verified_uid: Optional[str]) -> Tuple[str, Optional[float]]:
    """Enforces per-user UTC daily cap (AI_DAILY_USER_CAP=10) and optional global cap (AI_DAILY_GLOBAL_CAP)."""
    if not verified_uid:
        raise HTTPException(
            status_code=401,
            detail="Sign in required to generate AI bugs.",
        )

    user_cap = _get_ai_daily_user_cap()
    global_cap = _get_ai_daily_global_cap()
    now_utc = datetime.now(timezone.utc)
    utc_day = now_utc.strftime("%Y-%m-%d")
    now_mono = time.monotonic()
    actor_key = f"u:{verified_uid}:{utc_day}"

    with _AI_LIVE_LOCK:
        if len(_AI_LIVE_DAILY_BUCKETS) > 5000:
            stale = [
                k for k in _AI_LIVE_DAILY_BUCKETS.keys()
                if not k.endswith(f":{utc_day}")
            ]
            for k in stale:
                _AI_LIVE_DAILY_BUCKETS.pop(k, None)

        utc_midnight_ts = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        while _AI_LIVE_GLOBAL_BUCKET and _AI_LIVE_GLOBAL_BUCKET[0] < utc_midnight_ts:
            _AI_LIVE_GLOBAL_BUCKET.popleft()
        if global_cap > 0 and len(_AI_LIVE_GLOBAL_BUCKET) >= global_cap:
            raise HTTPException(
                status_code=429,
                detail="Daily live AI generation capacity reached. Try again tomorrow or solve from the main catalog.",
            )

        bucket = _AI_LIVE_DAILY_BUCKETS.setdefault(actor_key, deque())
        while bucket and (now_mono - bucket[0]) > _AI_LIVE_WINDOW_SEC:
            bucket.popleft()

        if len(bucket) >= user_cap:
            raise HTTPException(
                status_code=429,
                detail=f"Daily AI bug limit reached ({user_cap}/day). Try again tomorrow or solve from the main catalog.",
            )

        bucket.append(now_mono)
        global_ts: Optional[float] = None
        if global_cap > 0:
            global_ts = now_utc.timestamp()
            _AI_LIVE_GLOBAL_BUCKET.append(global_ts)
        return actor_key, global_ts


def _rollback_live_ai_quota(quota_key: str, global_ts: Optional[float]) -> None:
    with _AI_LIVE_LOCK:
        bucket = _AI_LIVE_DAILY_BUCKETS.get(quota_key)
        if bucket:
            bucket.pop()
        if global_ts is not None:
            try:
                _AI_LIVE_GLOBAL_BUCKET.remove(global_ts)
            except ValueError:
                pass
