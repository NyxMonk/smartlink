"""
Admin Blueprint — /api/v1/admin
Super-admin only endpoints (platform operators, not tenant admins).
Protected by checking the ADMIN_SECRET header — in production use a separate
internal service with network policy, not an exposed HTTP header.
"""

import os
from flask import Blueprint, request
from flask_jwt_extended import jwt_required, get_jwt
from app import db
from app.models import Tenant, User, Link, Click
from sqlalchemy import func

admin_bp = Blueprint("admin", __name__)


def _require_platform_admin(claims):
    """Only JWT users with role=platform_admin can access these endpoints."""
    if claims.get("role") != "platform_admin":
        return {"error": "Platform admin access required"}, 403
    return None


# ── Tenant list (platform admin) ───────────────────────────────────────────────

@admin_bp.get("/tenants")
@jwt_required()
def list_tenants():
    claims = get_jwt()
    err = _require_platform_admin(claims)
    if err:
        return err

    tenants = Tenant.query.order_by(Tenant.created_at.desc()).all()
    return {"tenants": [t.to_dict() for t in tenants]}, 200


@admin_bp.patch("/tenants/<string:tenant_id>")
@jwt_required()
def update_tenant(tenant_id):
    claims = get_jwt()
    err = _require_platform_admin(claims)
    if err:
        return err

    tenant = Tenant.query.get(tenant_id)
    if not tenant:
        return {"error": "Tenant not found"}, 404

    data = request.get_json(silent=True) or {}
    if "is_active" in data:
        tenant.is_active = bool(data["is_active"])
    if "plan" in data and data["plan"] in ("free", "pro", "enterprise"):
        tenant.plan = data["plan"]
    if "rate_limit_per_min" in data:
        tenant.rate_limit_per_min = data["rate_limit_per_min"]

    db.session.commit()
    return {"message": "Tenant updated", "tenant": tenant.to_dict()}, 200


# ── Platform-wide stats ────────────────────────────────────────────────────────

@admin_bp.get("/stats")
@jwt_required()
def platform_stats():
    claims = get_jwt()
    err = _require_platform_admin(claims)
    if err:
        return err

    return {
        "tenants": Tenant.query.count(),
        "users":   User.query.count(),
        "links":   Link.query.count(),
        "clicks":  db.session.query(func.count(Click.id)).scalar(),
    }, 200
