import html
from typing import Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response

from core.auth import _require_verified_user
from core.config import _PUBLIC_PROFILE_MAX_PER_MIN, _PUBLIC_PROFILE_MIN_INTERVAL_SEC
from core.rate_limit import _check_bucket_rate_limit, _get_client_ip
from core.state import _PUBLIC_PROFILE_RATE_BUCKETS, _PUBLIC_PROFILE_RATE_LOCK
from database import (
    VALID_MODES,
    UsernameConflictError,
    compute_activity_summary,
    compute_unified_streak,
    ensure_user_profile,
    fetch_leaderboard_page_with_cache_status,
    fetch_profile_me_bundle,
    fetch_public_profile_by_username,
    fetch_public_profile_dossier,
    fetch_user_profile,
    fetch_user_solve_history,
    normalize_mode,
    reconcile_user_xp_and_solves,
    update_user_profile_settings,
)
from schemas import ProfileUpdateRequest

router = APIRouter()


@router.get("/profile/{user_id}")
def get_user_profile(
    user_id: str,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Enforces strict JWT verification + owner match (Fixes Bug #2 IDOR)."""
    verified_user, token = _require_verified_user(authorization)
    if verified_user["id"] != user_id:
        raise HTTPException(status_code=403, detail="Forbidden: cannot access another user's profile.")

    profile = fetch_user_profile(user_id=verified_user["id"], access_token=token)
    if not profile:
        profile = ensure_user_profile(
            user_id=verified_user["id"],
            username=verified_user.get("username"),
        )

    solve_rows = fetch_user_solve_history(user_id=verified_user["id"], access_token=token)
    score_val, total_solved = reconcile_user_xp_and_solves(
        user_id=verified_user["id"],
        profile=profile,
        solve_rows=solve_rows,
        persist_if_drifted=True,
    )
    activity = compute_activity_summary(solve_rows)
    effective_streak, unified_max_streak, resolved_last_streak_date = compute_unified_streak(
        profile,
        solve_rows,
    )

    solved_ids_by_mode: Dict[str, List[int]] = {m: [] for m in VALID_MODES}
    seen_solved_pairs: Set[Tuple[str, int]] = set()
    for sr in solve_rows:
        pid_raw = sr.get("problem_id")
        if pid_raw is None:
            continue
        sm = normalize_mode(sr.get("mode"))
        spid = int(pid_raw)
        if (sm, spid) not in seen_solved_pairs:
            seen_solved_pairs.add((sm, spid))
            solved_ids_by_mode.setdefault(sm, []).append(spid)

    return {
        **profile,
        **activity,
        "score": score_val,
        "total_xp": score_val,
        "solves": total_solved,
        "total_solved": total_solved,
        "streak": effective_streak,
        "current_streak": effective_streak,
        "max_streak": unified_max_streak,
        "last_streak_date": resolved_last_streak_date,
        "solved_ids_by_mode": solved_ids_by_mode,
        "recent_solves": solve_rows[:20],
    }


@router.get("/leaderboard")
def get_leaderboard(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    mode: Optional[str] = Query(None, max_length=32),
):
    payload, cache_status = fetch_leaderboard_page_with_cache_status(limit=limit, offset=offset, mode=mode)
    response.headers["X-Cache"] = cache_status
    return payload.get("leaderboard", [])


@router.get("/api/leaderboard")
def get_api_leaderboard(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    mode: Optional[str] = Query(None, max_length=32),
):
    """Live paginated global leaderboard sourced from Supabase / server runtime DB (zero PII)."""
    payload, cache_status = fetch_leaderboard_page_with_cache_status(limit=limit, offset=offset, mode=mode)
    response.headers["X-Cache"] = cache_status
    return payload


@router.get("/api/profile/me")
def get_my_profile(authorization: Optional[str] = Header(None, alias="Authorization")):
    """Authenticated live user dashboard bundle: rank, mode breakdown, difficulty stats & submissions."""
    verified_user, token = _require_verified_user(authorization)
    return fetch_profile_me_bundle(
        user_id=verified_user["id"],
        username=verified_user.get("username"),
        access_token=token,
    )


@router.put("/api/profile/me")
@router.patch("/api/profile/me")
def update_my_profile(
    payload: ProfileUpdateRequest,
    authorization: Optional[str] = Header(None, alias="Authorization"),
):
    """Updates editable profile fields while strictly locking the provider-verified email address."""
    verified_user, _ = _require_verified_user(authorization)
    if payload.email is not None:
        submitted_email = payload.email.strip().lower()
        verified_email = str(verified_user.get("email") or "").strip().lower()
        if submitted_email and submitted_email != verified_email:
            raise HTTPException(
                status_code=400,
                detail="Email address is verified by your sign-in provider and cannot be modified.",
            )
    try:
        updated = update_user_profile_settings(
            user_id=verified_user["id"],
            verified_email=verified_user.get("email") or "",
            raw_payload=payload.model_dump(exclude_unset=True),
        )
    except UsernameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "saved", "profile": updated}


@router.get("/api/profile/{username}")
def get_public_profile_by_handle(username: str, request: Request):
    """Read-only public profile lookup by username (zero PII / email)."""
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    dossier = fetch_public_profile_dossier(username)
    if not dossier:
        profile = fetch_public_profile_by_username(username)
        if not profile:
            raise HTTPException(status_code=404, detail="Developer profile not found")
        for forbidden in ("id", "user_id", "email"):
            profile.pop(forbidden, None)
        return profile

    forbidden_keys = (
        "email",
        "password",
        "access_token",
        "token",
        "settings",
        "user_code",
        "buggy_code",
        "submitted_code",
        "patch",
    )
    prof = dossier.get("profile")
    if isinstance(prof, dict):
        for k in forbidden_keys + ("id", "user_id"):
            prof.pop(k, None)
    for k in forbidden_keys:
        dossier.pop(k, None)
    return dossier


@router.get("/public-profile/{username}")
def get_public_profile(username: str, request: Request):
    """Unauthenticated, read-only public profile endpoint (zero PII leaked)."""
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    profile = fetch_public_profile_by_username(username)
    if not profile:
        raise HTTPException(status_code=404, detail="Developer profile not found")

    # Defense-in-depth: strip any private keys before serializing
    for forbidden in ("id", "user_id", "email"):
        profile.pop(forbidden, None)
    return profile


@router.get("/api/users/{user_id}/public-profile")
def get_public_engineer_dossier(user_id: str, request: Request):
    """
    Bundled read-only Codeforces-style public engineer dossier (stats, difficulty/category
    breakdown, 12-week heatmap activity, and solved challenge metadata without code patches).
    """
    _check_bucket_rate_limit(
        lock=_PUBLIC_PROFILE_RATE_LOCK,
        buckets=_PUBLIC_PROFILE_RATE_BUCKETS,
        client_ip=_get_client_ip(request),
        min_interval=_PUBLIC_PROFILE_MIN_INTERVAL_SEC,
        max_per_min=_PUBLIC_PROFILE_MAX_PER_MIN,
        wait_msg="Too many profile lookups. Please wait a moment.",
        cap_msg="Public profile lookup rate limit reached. Try again in a minute.",
    )
    dossier = fetch_public_profile_dossier(user_id)
    if not dossier:
        raise HTTPException(status_code=404, detail="Engineer profile not found")

    forbidden_keys = (
        "email",
        "password",
        "access_token",
        "token",
        "settings",
        "user_code",
        "buggy_code",
        "submitted_code",
        "patch",
    )
    prof = dossier.get("profile")
    if isinstance(prof, dict):
        for k in forbidden_keys + ("id", "user_id"):
            prof.pop(k, None)
    for k in forbidden_keys:
        dossier.pop(k, None)
    return dossier


def _badge_tier_palette(solves_cnt: int, found: bool = True) -> Dict[str, str]:
    if not found:
        return {
            "c1": "#64748b",
            "c2": "#334155",
            "c3": "#1e293b",
            "accent": "#94a3b8",
            "sparkle": "#64748b",
            "metal_name": "Unranked",
        }
    if solves_cnt >= 50:
        return {
            "c1": "#6ee7b7",
            "c2": "#10b981",
            "c3": "#047857",
            "accent": "#34d399",
            "sparkle": "#a7f3d0",
            "metal_name": "Emerald Diamond",
        }
    if solves_cnt >= 25:
        return {
            "c1": "#fef08a",
            "c2": "#eab308",
            "c3": "#a16207",
            "accent": "#facc15",
            "sparkle": "#fef9c3",
            "metal_name": "Gold",
        }
    if solves_cnt >= 10:
        return {
            "c1": "#e2e8f0",
            "c2": "#94a3b8",
            "c3": "#475569",
            "accent": "#e2e8f0",
            "sparkle": "#f8fafc",
            "metal_name": "Silver",
        }
    return {
        "c1": "#cd7f32",
        "c2": "#f4b183",
        "c3": "#8c4a1c",
        "accent": "#f4b183",
        "sparkle": "#fed7aa",
        "metal_name": "Bronze",
    }


@router.get("/badge/{username}.svg")
def get_readme_badge_svg(
    username: str,
    style: Optional[str] = Query(None, description="Optional 'pill' for legacy horizontal badge"),
):
    """Embeddable dynamic GitHub README SVG medal (or ?style=pill) with strict XML escaping and 30m caching."""
    profile = fetch_public_profile_by_username(username)
    safe_user = html.escape(str(username or "Engineer"), quote=True)

    if (style or "").strip().lower() == "pill":
        left_text = "LeeIQ"
        if not profile:
            right_text = "Profile Not Found"
            right_bg = "#1e293b"
            right_fg = "#94a3b8"
            accent_stroke = "#334155"
        else:
            safe_tier = html.escape(str(profile.get("tier") or "Bug Hunter I"), quote=True)
            solves_cnt = int(profile.get("solves") or 0)
            streak_cnt = int(profile.get("streak") or 0)
            right_text = f"★ {safe_tier} • {solves_cnt} Bugs • {streak_cnt}d Streak"
            right_bg = "#0e4429"
            right_fg = "#e2e8f0"
            accent_stroke = "#10b981"

        left_width = 76
        right_width = max(130, int(len(html.unescape(right_text)) * 6.9) + 26)
        total_width = left_width + right_width
        right_center_x = left_width + (right_width / 2.0)

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total_width}" height="28" role="img" aria-label="LeeIQ badge for {safe_user}">
  <title>LeeIQ: {safe_user}</title>
  <defs>
    <clipPath id="r">
      <rect width="{total_width}" height="28" rx="6" fill="#fff"/>
    </clipPath>
  </defs>
  <g clip-path="url(#r)">
    <rect width="{left_width}" height="28" fill="#0d1117"/>
    <rect x="{left_width}" width="{right_width}" height="28" fill="{right_bg}"/>
  </g>
  <rect x="0.5" y="0.5" width="{total_width - 1}" height="27" rx="5.5" fill="none" stroke="{accent_stroke}" stroke-opacity="0.65"/>
  <circle cx="14" cy="14" r="4" fill="#10b981"/>
  <g font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11" font-weight="600" text-rendering="geometricPrecision">
    <text x="24" y="18" fill="#10b981">{left_text}</text>
    <text x="{right_center_x:.1f}" y="18" fill="{right_fg}" text-anchor="middle">{right_text}</text>
  </g>
</svg>"""
        return Response(
            content=svg,
            media_type="image/svg+xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=1800"},
        )

    # Default: Collectible Circular Achievement Medal SVG (180x210)
    if not profile:
        pal = _badge_tier_palette(0, found=False)
        tier_line = "PROFILE NOT FOUND"
        stats_line = "LEEIQ  •  UNRANKED"
    else:
        solves_cnt = int(profile.get("solves") or 0)
        streak_cnt = int(profile.get("streak") or 0)
        raw_tier = str(profile.get("tier") or "Bug Hunter I").strip().upper()
        tier_line = html.escape(raw_tier, quote=True)
        stats_line = f"{solves_cnt} BUGS  •  {streak_cnt}D STREAK"
        pal = _badge_tier_palette(solves_cnt, found=True)

    tier_font_size = "10.5" if len(html.unescape(tier_line)) <= 16 else "9.2"

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="180" height="210" viewBox="0 0 180 210" role="img" aria-label="LeeIQ {pal['metal_name']} Achievement Medal for {safe_user}">
  <title>LeeIQ Medal — {safe_user} ({tier_line})</title>
  <defs>
    <linearGradient id="rim-grad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{pal['c1']}"/>
      <stop offset="50%" stop-color="{pal['c2']}"/>
      <stop offset="100%" stop-color="{pal['c3']}"/>
    </linearGradient>
    <linearGradient id="rim-bevel" x1="100%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0.45"/>
      <stop offset="50%" stop-color="#000000" stop-opacity="0.15"/>
      <stop offset="100%" stop-color="#ffffff" stop-opacity="0.25"/>
    </linearGradient>
    <radialGradient id="crest-grad" cx="42%" cy="35%" r="65%">
      <stop offset="0%" stop-color="#1e293b"/>
      <stop offset="100%" stop-color="#0b1120"/>
    </radialGradient>
    <linearGradient id="ribbon-bg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#141b26"/>
      <stop offset="100%" stop-color="#090d14"/>
    </linearGradient>
    <filter id="medal-shadow" x="-15%" y="-15%" width="130%" height="130%">
      <feDropShadow dx="0" dy="5" stdDeviation="5" flood-color="#000000" flood-opacity="0.65"/>
    </filter>
  </defs>

  <!-- Outer Metallic Medal Ring -->
  <circle cx="90" cy="86" r="68" fill="url(#rim-grad)" filter="url(#medal-shadow)"/>
  <circle cx="90" cy="86" r="64" fill="none" stroke="url(#rim-bevel)" stroke-width="1.5"/>

  <!-- Inner Dark Crest -->
  <circle cx="90" cy="86" r="57" fill="url(#crest-grad)" stroke="#05080f" stroke-width="1.5"/>
  <circle cx="90" cy="86" r="52" fill="none" stroke="url(#rim-grad)" stroke-width="0.75" stroke-opacity="0.35" stroke-dasharray="3 3"/>

  <!-- Glossy Top-Left Glass Specular Highlight -->
  <path d="M 40 70 A 53 53 0 0 1 130 50 A 66 66 0 0 0 43 86 Z" fill="#ffffff" opacity="0.18"/>

  <!-- Top Micro-Label -->
  <text x="90" y="48" fill="{pal['accent']}" font-family="'JetBrains Mono',Consolas,monospace" font-size="8.5" font-weight="700" letter-spacing="2.8" text-anchor="middle" opacity="0.9">LEEIQ</text>

  <!-- Center Vector Bug-Shield / Terminal Crest -->
  <g transform="translate(90, 88)">
    <!-- Shield Body -->
    <path d="M 0 -24 L 22 -15 L 22 4 C 22 18 11 26 0 30 C -11 26 -22 18 -22 4 L -22 -15 Z"
          fill="#0d1422" stroke="url(#rim-grad)" stroke-width="2.4" stroke-linejoin="round"/>
    <!-- Inner Shield Highlight -->
    <path d="M 0 -19 L 17 -12 L 17 3 C 17 14 8 20 0 24 C -8 20 -17 14 -17 3 L -17 -12 Z"
          fill="url(#rim-grad)" fill-opacity="0.12"/>
    <!-- Terminal Prompt & Patch Check inside Shield -->
    <path d="M -9 -3 L -2 3 L -9 9" fill="none" stroke="url(#rim-grad)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
    <line x1="1" y1="9" x2="10" y2="9" stroke="{pal['accent']}" stroke-width="2.4" stroke-linecap="round"/>
    <!-- Subtle Bug Antennae Crown -->
    <path d="M -6 -25 L -10 -30 M 6 -25 L 10 -30" stroke="url(#rim-grad)" stroke-width="1.8" stroke-linecap="round"/>
  </g>

  <!-- Sparkling Star Accents -->
  <path d="M 49 69 L 51 73 L 55 75 L 51 77 L 49 81 L 47 77 L 43 75 L 47 73 Z" fill="{pal['sparkle']}" opacity="0.9"/>
  <path d="M 131 62 L 132.5 65.5 L 136 67 L 132.5 68.5 L 131 72 L 129.5 68.5 L 126 67 L 129.5 65.5 Z" fill="{pal['sparkle']}" opacity="0.85"/>
  <circle cx="52" cy="108" r="1.5" fill="{pal['sparkle']}" opacity="0.65"/>
  <circle cx="129" cy="106" r="1.5" fill="{pal['sparkle']}" opacity="0.65"/>

  <!-- Bottom Overlapping Ribbon Banner -->
  <g filter="url(#medal-shadow)">
    <rect x="12" y="139" width="156" height="54" rx="10" fill="url(#ribbon-bg)" stroke="url(#rim-grad)" stroke-width="1.8"/>
    <line x1="22" y1="143" x2="158" y2="143" stroke="#ffffff" stroke-opacity="0.08" stroke-width="1"/>
  </g>

  <text x="90" y="161" fill="{pal['accent']}" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="{tier_font_size}" font-weight="700" letter-spacing="0.8" text-anchor="middle" text-rendering="geometricPrecision">{tier_line}</text>
  <text x="90" y="180" fill="#cbd5e1" font-family="'JetBrains Mono',Consolas,monospace" font-size="9.5" font-weight="600" letter-spacing="0.4" text-anchor="middle" text-rendering="geometricPrecision">{stats_line}</text>
</svg>"""

    return Response(
        content=svg,
        media_type="image/svg+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=1800"},
    )
