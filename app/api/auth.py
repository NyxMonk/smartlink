"""
Auth Blueprint — /api/v1/auth
Handles: register, login, refresh, logout, /me
"""

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import (
    create_access_token, create_refresh_token,
    jwt_required, get_jwt_identity, get_jwt
)
from app import db, limiter
from app.models import User, Tenant
from app.utils.validators import validate_email, validate_password
import uuid

auth_bp = Blueprint("auth", __name__)

# ── Rate limits ────────────────────────────────────────────────────────────────
# Auth endpoints are the prime target for brute-force — limit aggressively
AUTH_RATE_LIMIT = "10 per minute"


@auth_bp.post("/register")
@limiter.limit(AUTH_RATE_LIMIT)
def register():
    """
    Register a new tenant + first admin user in one shot.
    Subsequent users are added by the tenant admin.
    """
    data = request.get_json(silent=True) or {}

    # ── Validation ─────────────────────────────────────────────────────────────
    required = ["tenant_name", "tenant_slug", "email", "password", "full_name"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        return {"error": f"Missing fields: {', '.join(missing)}"}, 400

    if not validate_email(data["email"]):
        return {"error": "Invalid email address"}, 400

    ok, msg = validate_password(data["password"])
    if not ok:
        return {"error": msg}, 400

    slug = data["tenant_slug"].lower().strip()
    if not slug.replace("-", "").isalnum():
        return {"error": "Tenant slug must be alphanumeric with hyphens only"}, 400

    # ── Uniqueness checks ──────────────────────────────────────────────────────
    if Tenant.query.filter_by(slug=slug).first():
        return {"error": "Tenant slug already taken"}, 409

    # ── Create tenant + admin user (atomic) ────────────────────────────────────
    tenant = Tenant(name=data["tenant_name"], slug=slug)
    db.session.add(tenant)
    db.session.flush()   # get tenant.id without committing

    user = User(
        tenant_id=tenant.id,
        email=data["email"].lower().strip(),
        full_name=data["full_name"],
        role="admin",
    )
    user.set_password(data["password"])
    db.session.add(user)
    db.session.commit()

    # Issue tokens right away so user is logged in after registration
    identity = str(user.id)
    additional_claims = {
        "tenant_id": str(tenant.id),
        "role":      user.role,
        "email":     user.email,
    }
    access_token  = create_access_token(identity=identity, additional_claims=additional_claims)
    refresh_token = create_refresh_token(identity=identity, additional_claims=additional_claims)

    return {
        "message":       "Tenant and admin user created successfully",
        "access_token":  access_token,
        "refresh_token": refresh_token,
        "user":          user.to_dict(),
        "tenant":        tenant.to_dict(),
    }, 201


@auth_bp.post("/login")
@limiter.limit(AUTH_RATE_LIMIT)
def login():
    data = request.get_json(silent=True) or {}

    tenant_slug = data.get("tenant_slug", "").strip()
    email       = data.get("email", "").lower().strip()
    password    = data.get("password", "")

    if not all([tenant_slug, email, password]):
        return {"error": "tenant_slug, email, and password are required"}, 400

    # Look up tenant first to scope the user query
    tenant = Tenant.query.filter_by(slug=tenant_slug, is_active=True).first()
    if not tenant:
        return {"error": "Invalid credentials"}, 401  # don't leak tenant existence

    user = User.query.filter_by(tenant_id=tenant.id, email=email, is_active=True).first()
    if not user or not user.check_password(password):
        return {"error": "Invalid credentials"}, 401

    # Update last login
    from app.models import utcnow
    user.last_login_at = utcnow()
    db.session.commit()

    identity = str(user.id)
    additional_claims = {
        "tenant_id": str(tenant.id),
        "role":      user.role,
        "email":     user.email,
    }
    access_token  = create_access_token(identity=identity, additional_claims=additional_claims)
    refresh_token = create_refresh_token(identity=identity, additional_claims=additional_claims)

    return {
        "access_token":  access_token,
        "refresh_token": refresh_token,
        "user":          user.to_dict(),
        "tenant":        tenant.to_dict(),
    }, 200


@auth_bp.post("/refresh")
@jwt_required(refresh=True)
def refresh():
    """Rotate access token using a valid refresh token."""
    identity = get_jwt_identity()
    claims   = get_jwt()
    additional_claims = {
        "tenant_id": claims["tenant_id"],
        "role":      claims["role"],
        "email":     claims["email"],
    }
    new_access = create_access_token(identity=identity, additional_claims=additional_claims)
    return {"access_token": new_access}, 200


@auth_bp.get("/me")
@jwt_required()
def me():
    """Return the currently authenticated user's profile."""
    user_id   = get_jwt_identity()
    claims    = get_jwt()
    user      = User.query.get(user_id)
    if not user:
        return {"error": "User not found"}, 404
    return {**user.to_dict(), "tenant_id": claims["tenant_id"]}, 200


@auth_bp.post("/users")
@jwt_required()
def create_user():
    """Tenant admin can create additional users within the same tenant."""
    claims = get_jwt()
    if claims.get("role") != "admin":
        return {"error": "Admin access required"}, 403

    data = request.get_json(silent=True) or {}
    required = ["email", "password", "full_name"]
    missing = [f for f in required if not data.get(f)]
    if missing:
        return {"error": f"Missing fields: {', '.join(missing)}"}, 400

    if not validate_email(data["email"]):
        return {"error": "Invalid email"}, 400

    ok, msg = validate_password(data["password"])
    if not ok:
        return {"error": msg}, 400

    tenant_id = uuid.UUID(claims["tenant_id"])
    email     = data["email"].lower().strip()

    if User.query.filter_by(tenant_id=tenant_id, email=email).first():
        return {"error": "Email already registered in this tenant"}, 409

    user = User(
        tenant_id=tenant_id,
        email=email,
        full_name=data["full_name"],
        role=data.get("role", "user"),
    )
    user.set_password(data["password"])
    db.session.add(user)
    db.session.commit()
    return {"message": "User created", "user": user.to_dict()}, 201
