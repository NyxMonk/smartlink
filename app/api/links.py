"""
Links Blueprint — /api/v1/links
CRUD operations for short links.
"""

import uuid
import string
import random
from datetime import datetime, timezone
from flask import Blueprint, request, current_app
from flask_jwt_extended import jwt_required, get_jwt_identity, get_jwt
from app import db, limiter
from app.models import Link, User
from app.utils.cache import cache_get, cache_set, cache_delete

links_bp = Blueprint("links", __name__)

ALIAS_CHARS  = string.ascii_letters + string.digits   # 62-char alphabet
ALIAS_LENGTH = 7   # 62^7 = 3.5 trillion combinations — plenty

LINK_RATE_LIMIT = "60 per minute"


def _generate_alias() -> str:
    """Generate a random 7-char alphanumeric alias. Retry on collision."""
    for _ in range(10):
        alias = "".join(random.choices(ALIAS_CHARS, k=ALIAS_LENGTH))
        if not Link.query.filter_by(alias=alias).first():
            return alias
    raise RuntimeError("Failed to generate unique alias — try again")


def _get_tenant_id(claims) -> uuid.UUID:
    return uuid.UUID(claims["tenant_id"])


# ── CREATE ─────────────────────────────────────────────────────────────────────

@links_bp.post("/")
@jwt_required()
@limiter.limit(LINK_RATE_LIMIT)
def create_link():
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = _get_tenant_id(claims)

    data = request.get_json(silent=True) or {}

    original_url = data.get("original_url", "").strip()
    if not original_url:
        return {"error": "original_url is required"}, 400
    if not original_url.startswith(("http://", "https://")):
        return {"error": "original_url must start with http:// or https://"}, 400

    # Custom alias handling
    alias = data.get("alias", "").strip()
    if alias:
        if not alias.replace("-", "").isalnum() or len(alias) < 3 or len(alias) > 60:
            return {"error": "Custom alias must be 3–60 alphanumeric characters"}, 400
        if Link.query.filter_by(alias=alias).first():
            return {"error": "Alias already taken"}, 409
    else:
        alias = _generate_alias()

    # Expiry handling
    expires_at = None
    if data.get("expires_at"):
        try:
            expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
            if expires_at <= datetime.now(timezone.utc):
                return {"error": "expires_at must be in the future"}, 400
        except ValueError:
            return {"error": "expires_at must be ISO 8601 format"}, 400

    link = Link(
        tenant_id=tenant_id,
        creator_id=uuid.UUID(user_id),
        original_url=original_url,
        alias=alias,
        title=data.get("title"),
        expires_at=expires_at,
    )
    db.session.add(link)
    db.session.commit()

    return {"message": "Link created", "link": link.to_dict(current_app.config["BASE_URL"])}, 201


# ── LIST ───────────────────────────────────────────────────────────────────────

@links_bp.get("/")
@jwt_required()
def list_links():
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = _get_tenant_id(claims)
    role      = claims.get("role")

    page     = request.args.get("page",     1,    type=int)
    per_page = min(request.args.get("limit", 20, type=int), 100)

    query = Link.query.filter_by(tenant_id=tenant_id)

    # Regular users see only their own links
    if role != "admin":
        query = query.filter_by(creator_id=uuid.UUID(user_id))

    query = query.order_by(Link.created_at.desc())
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    base_url = current_app.config["BASE_URL"]
    return {
        "links":   [l.to_dict(base_url) for l in pagination.items],
        "total":   pagination.total,
        "page":    page,
        "pages":   pagination.pages,
        "per_page": per_page,
    }, 200


# ── GET ONE ────────────────────────────────────────────────────────────────────

@links_bp.get("/<string:link_id>")
@jwt_required()
def get_link(link_id):
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = _get_tenant_id(claims)
    role      = claims.get("role")

    link = Link.query.filter_by(id=link_id, tenant_id=tenant_id).first()
    if not link:
        return {"error": "Link not found"}, 404

    if role != "admin" and str(link.creator_id) != user_id:
        return {"error": "Access denied"}, 403

    return {"link": link.to_dict(current_app.config["BASE_URL"])}, 200


# ── UPDATE ─────────────────────────────────────────────────────────────────────

@links_bp.patch("/<string:link_id>")
@jwt_required()
def update_link(link_id):
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = _get_tenant_id(claims)
    role      = claims.get("role")

    link = Link.query.filter_by(id=link_id, tenant_id=tenant_id).first()
    if not link:
        return {"error": "Link not found"}, 404
    if role != "admin" and str(link.creator_id) != user_id:
        return {"error": "Access denied"}, 403

    data = request.get_json(silent=True) or {}

    if "title" in data:
        link.title = data["title"]
    if "is_active" in data:
        link.is_active = bool(data["is_active"])
    if "expires_at" in data:
        if data["expires_at"] is None:
            link.expires_at = None
        else:
            try:
                link.expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
            except ValueError:
                return {"error": "expires_at must be ISO 8601"}, 400

    db.session.commit()

    # Invalidate redirect cache for this alias
    cache_delete(f"link:{link.alias}")

    return {"message": "Link updated", "link": link.to_dict(current_app.config["BASE_URL"])}, 200


# ── DELETE ─────────────────────────────────────────────────────────────────────

@links_bp.delete("/<string:link_id>")
@jwt_required()
def delete_link(link_id):
    claims    = get_jwt()
    user_id   = get_jwt_identity()
    tenant_id = _get_tenant_id(claims)
    role      = claims.get("role")

    link = Link.query.filter_by(id=link_id, tenant_id=tenant_id).first()
    if not link:
        return {"error": "Link not found"}, 404
    if role != "admin" and str(link.creator_id) != user_id:
        return {"error": "Access denied"}, 403

    cache_delete(f"link:{link.alias}")
    db.session.delete(link)
    db.session.commit()
    return {"message": "Link deleted"}, 200
