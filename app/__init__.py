"""
SmartLink - Cloud-Native Multi-Tenant Link Management Platform
Flask Application Factory
"""

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_jwt_extended import JWTManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import redis
import os

db = SQLAlchemy()
jwt = JWTManager()
limiter = Limiter(key_func=get_remote_address)
redis_client = None


def create_app(config_name=None):
    app = Flask(__name__)

    # ── Configuration ─────────────────────────────────────────────────────────
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "postgresql://smartlink:smartlink@localhost:5432/smartlink"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "pool_size": 10,
        "pool_timeout": 30,
        "pool_recycle": 1800,
    }
    app.config["JWT_SECRET_KEY"] = os.environ.get("JWT_SECRET_KEY", "change-me-in-prod")
    app.config["JWT_ACCESS_TOKEN_EXPIRES"] = 3600          # 1 hour
    app.config["JWT_REFRESH_TOKEN_EXPIRES"] = 604800       # 7 days
    app.config["BASE_URL"] = os.environ.get("BASE_URL", "http://localhost:5000")
    app.config["REDIS_URL"] = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    app.config["RATELIMIT_STORAGE_URL"] = app.config["REDIS_URL"]

    # ── Extensions ────────────────────────────────────────────────────────────
    db.init_app(app)
    jwt.init_app(app)
    limiter.init_app(app)

    # Redis client (optional, graceful degradation if unavailable)
    global redis_client
    try:
        redis_client = redis.from_url(app.config["REDIS_URL"], decode_responses=True)
        redis_client.ping()
        app.logger.info("Redis connected ✓")
    except Exception:
        app.logger.warning("Redis unavailable — caching disabled")
        redis_client = None

    # ── Blueprints ────────────────────────────────────────────────────────────
    from app.api.auth import auth_bp
    from app.api.links import links_bp
    from app.api.analytics import analytics_bp
    from app.api.redirect import redirect_bp
    from app.api.admin import admin_bp

    app.register_blueprint(auth_bp,      url_prefix="/api/v1/auth")
    app.register_blueprint(links_bp,     url_prefix="/api/v1/links")
    app.register_blueprint(analytics_bp, url_prefix="/api/v1/analytics")
    app.register_blueprint(redirect_bp,  url_prefix="")        # /{alias}  at root
    app.register_blueprint(admin_bp,     url_prefix="/api/v1/admin")

    # ── JWT error handlers ────────────────────────────────────────────────────
    @jwt.expired_token_loader
    def expired_token_callback(jwt_header, jwt_payload):
        return {"error": "Token has expired", "code": "TOKEN_EXPIRED"}, 401

    @jwt.invalid_token_loader
    def invalid_token_callback(error):
        return {"error": "Invalid token", "code": "INVALID_TOKEN"}, 401

    @jwt.unauthorized_loader
    def missing_token_callback(error):
        return {"error": "Authorization token required", "code": "MISSING_TOKEN"}, 401

    # ── Health check ──────────────────────────────────────────────────────────
    @app.route("/health")
    def health():
        return {"status": "ok", "service": "smartlink-api"}, 200

    return app
