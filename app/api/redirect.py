"""
Redirect Blueprint — /{alias}
This is the HOTTEST path in the system (every user click hits this).
Performance strategy:
  1. Check Redis cache first (sub-millisecond)
  2. If cache miss → query PostgreSQL → populate cache
  3. Write click event asynchronously (via Redis queue or direct DB write)
"""

import json
from datetime import datetime, timezone
from flask import Blueprint, redirect, request, current_app
from app import db
from app.models import Link, Click
from app.utils.cache import cache_get, cache_set
from app.utils.device import parse_device_type

redirect_bp = Blueprint("redirect", __name__)

CACHE_TTL = 300   # 5 minutes — good balance between freshness and performance


@redirect_bp.get("/<string:alias>")
def resolve(alias):
    """
    Resolve a short alias to its original URL and redirect.
    Flow:
      Redis HIT  → redirect (< 1ms)
      Redis MISS → DB query → cache → redirect (~5ms)
    """
    # ── 1. Cache lookup ────────────────────────────────────────────────────────
    cached = cache_get(f"link:{alias}")
    if cached:
        link_data = json.loads(cached)

        # Check expiry even from cache
        if link_data.get("expires_at"):
            exp = datetime.fromisoformat(link_data["expires_at"])
            if datetime.now(timezone.utc) > exp:
                return _expired_response(alias)

        if not link_data.get("is_active"):
            return _not_found_response(alias)

        # Log click (fire-and-forget pattern)
        _record_click_async(link_data["id"], link_data["tenant_id"])

        return redirect(link_data["original_url"], code=301)

    # ── 2. DB lookup ───────────────────────────────────────────────────────────
    link = Link.query.filter_by(alias=alias).first()

    if not link:
        return _not_found_response(alias)

    if not link.is_active:
        return _not_found_response(alias)

    if link.is_expired():
        return _expired_response(alias)

    # ── 3. Populate cache ──────────────────────────────────────────────────────
    cache_payload = {
        "id":           str(link.id),
        "tenant_id":    str(link.tenant_id),
        "original_url": link.original_url,
        "is_active":    link.is_active,
        "expires_at":   link.expires_at.isoformat() if link.expires_at else None,
    }
    cache_set(f"link:{alias}", json.dumps(cache_payload), ttl=CACHE_TTL)

    # ── 4. Record click ────────────────────────────────────────────────────────
    _record_click(link)

    return redirect(link.original_url, code=301)


def _record_click(link: Link):
    """
    Write click to DB synchronously.
    In production, push to a Redis queue and process with a Celery worker
    so redirect latency is not affected by the DB write.
    """
    click = Click(
        link_id=link.id,
        tenant_id=link.tenant_id,
        ip_address=_get_ip(),
        user_agent=request.user_agent.string[:500] if request.user_agent.string else None,
        referer=request.referrer[:500] if request.referrer else None,
        device_type=parse_device_type(request.user_agent.string or ""),
    )
    # Also bump denormalized counter
    link.click_count = (link.click_count or 0) + 1

    db.session.add(click)
    db.session.commit()


def _record_click_async(link_id: str, tenant_id: str):
    """
    Lightweight version for cached hits — still writes to DB.
    Production improvement: push to Redis Stream instead.
    """
    from app.models import utcnow
    click = Click(
        link_id=link_id,
        tenant_id=tenant_id,
        ip_address=_get_ip(),
        user_agent=request.user_agent.string[:500] if request.user_agent.string else None,
        referer=request.referrer[:500] if request.referrer else None,
        device_type=parse_device_type(request.user_agent.string or ""),
    )
    # Increment click_count directly with SQL UPDATE (no lock contention)
    from app.models import Link as LinkModel
    LinkModel.query.filter_by(id=link_id).update(
        {"click_count": LinkModel.click_count + 1}
    )
    db.session.add(click)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


def _get_ip() -> str:
    """Respect X-Forwarded-For from Nginx/Kubernetes ingress."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or ""


def _not_found_response(alias: str):
    return {"error": f"Link '{alias}' not found or inactive"}, 404


def _expired_response(alias: str):
    return {"error": f"Link '{alias}' has expired"}, 410
