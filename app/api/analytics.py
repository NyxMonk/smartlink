"""
Analytics Blueprint — /api/v1/analytics
Dashboard APIs: per-link stats, tenant overview, time-series, device breakdown.
All queries are tenant-scoped — no cross-tenant data leakage possible.
"""

from flask import Blueprint, request
from flask_jwt_extended import jwt_required, get_jwt_identity, get_jwt
from sqlalchemy import func, text
from datetime import datetime, timezone, timedelta
import uuid

from app import db
from app.models import Link, Click

analytics_bp = Blueprint("analytics", __name__)


def _parse_dates():
    """Helper to parse date range from query params. Defaults to last 30 days."""
    now = datetime.now(timezone.utc)
    default_start = now - timedelta(days=30)

    start_str = request.args.get("start")
    end_str   = request.args.get("end")

    try:
        start = datetime.fromisoformat(start_str) if start_str else default_start
        end   = datetime.fromisoformat(end_str)   if end_str   else now
    except ValueError:
        start, end = default_start, now

    return start, end


# ── Tenant Overview ────────────────────────────────────────────────────────────

@analytics_bp.get("/overview")
@jwt_required()
def tenant_overview():
    """
    High-level metrics for the whole tenant:
    - Total links, active links
    - Total clicks in date range
    - Top 5 performing links
    """
    claims    = get_jwt()
    tenant_id = uuid.UUID(claims["tenant_id"])
    start, end = _parse_dates()

    total_links  = Link.query.filter_by(tenant_id=tenant_id).count()
    active_links = Link.query.filter_by(tenant_id=tenant_id, is_active=True).count()

    total_clicks = db.session.query(func.count(Click.id)).filter(
        Click.tenant_id == tenant_id,
        Click.clicked_at >= start,
        Click.clicked_at <= end,
    ).scalar()

    # Top 5 links by click count in period
    top_links_q = (
        db.session.query(Link.alias, Link.title, Link.original_url, func.count(Click.id).label("clicks"))
        .join(Click, Click.link_id == Link.id)
        .filter(
            Click.tenant_id == tenant_id,
            Click.clicked_at >= start,
            Click.clicked_at <= end,
        )
        .group_by(Link.id)
        .order_by(func.count(Click.id).desc())
        .limit(5)
        .all()
    )
    top_links = [
        {"alias": r.alias, "title": r.title, "original_url": r.original_url, "clicks": r.clicks}
        for r in top_links_q
    ]

    return {
        "period":       {"start": start.isoformat(), "end": end.isoformat()},
        "total_links":  total_links,
        "active_links": active_links,
        "total_clicks": total_clicks,
        "top_links":    top_links,
    }, 200


# ── Per-Link Analytics ─────────────────────────────────────────────────────────

@analytics_bp.get("/links/<string:link_id>")
@jwt_required()
def link_analytics(link_id):
    """
    Detailed analytics for one link:
    - Clicks over time (daily buckets)
    - Device breakdown (desktop/mobile/tablet/bot)
    - Top referers
    - Top countries
    """
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = uuid.UUID(claims["tenant_id"])
    role      = claims.get("role")
    start, end = _parse_dates()

    link = Link.query.filter_by(id=link_id, tenant_id=tenant_id).first()
    if not link:
        return {"error": "Link not found"}, 404

    if role != "admin" and str(link.creator_id) != user_id:
        return {"error": "Access denied"}, 403

    # Time-series: clicks per day
    daily_clicks = (
        db.session.query(
            func.date_trunc("day", Click.clicked_at).label("day"),
            func.count(Click.id).label("clicks"),
        )
        .filter(
            Click.link_id   == link.id,
            Click.clicked_at >= start,
            Click.clicked_at <= end,
        )
        .group_by(text("day"))
        .order_by(text("day"))
        .all()
    )

    # Device breakdown
    device_breakdown = (
        db.session.query(Click.device_type, func.count(Click.id).label("count"))
        .filter(Click.link_id == link.id, Click.clicked_at >= start, Click.clicked_at <= end)
        .group_by(Click.device_type)
        .all()
    )

    # Top referers (limit 10)
    top_referers = (
        db.session.query(Click.referer, func.count(Click.id).label("count"))
        .filter(
            Click.link_id  == link.id,
            Click.clicked_at >= start,
            Click.clicked_at <= end,
            Click.referer.isnot(None),
        )
        .group_by(Click.referer)
        .order_by(func.count(Click.id).desc())
        .limit(10)
        .all()
    )

    # Top countries
    top_countries = (
        db.session.query(Click.country, func.count(Click.id).label("count"))
        .filter(
            Click.link_id  == link.id,
            Click.clicked_at >= start,
            Click.clicked_at <= end,
            Click.country.isnot(None),
        )
        .group_by(Click.country)
        .order_by(func.count(Click.id).desc())
        .limit(10)
        .all()
    )

    total_in_period = sum(r.clicks for r in daily_clicks)

    return {
        "link": link.to_dict(),
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "total_clicks": total_in_period,
        "daily_clicks": [
            {"date": r.day.date().isoformat(), "clicks": r.clicks}
            for r in daily_clicks
        ],
        "device_breakdown": [
            {"device": r.device_type or "unknown", "count": r.count}
            for r in device_breakdown
        ],
        "top_referers": [
            {"referer": r.referer, "count": r.count}
            for r in top_referers
        ],
        "top_countries": [
            {"country": r.country, "count": r.count}
            for r in top_countries
        ],
    }, 200


# ── Time-series for all tenant links ──────────────────────────────────────────

@analytics_bp.get("/timeseries")
@jwt_required()
def tenant_timeseries():
    """Aggregate daily click counts across all tenant links."""
    claims    = get_jwt()
    tenant_id = uuid.UUID(claims["tenant_id"])
    start, end = _parse_dates()

    rows = (
        db.session.query(
            func.date_trunc("day", Click.clicked_at).label("day"),
            func.count(Click.id).label("clicks"),
        )
        .filter(
            Click.tenant_id  == tenant_id,
            Click.clicked_at >= start,
            Click.clicked_at <= end,
        )
        .group_by(text("day"))
        .order_by(text("day"))
        .all()
    )

    return {
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "timeseries": [
            {"date": r.day.date().isoformat(), "clicks": r.clicks}
            for r in rows
        ],
    }, 200
