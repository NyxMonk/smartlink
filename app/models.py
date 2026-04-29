"""
Database Models — PostgreSQL schema for SmartLink

Multi-tenancy strategy: ROW-BASED (tenant_id column on every table)
Rationale: Simpler ops than DB-per-tenant, more flexible than schema-per-tenant,
and perfectly scalable to thousands of tenants with proper indexing.
"""

import uuid
from datetime import datetime, timezone
from app import db
from werkzeug.security import generate_password_hash, check_password_hash


def utcnow():
    return datetime.now(timezone.utc)


# ── Tenant ─────────────────────────────────────────────────────────────────────

class Tenant(db.Model):
    """
    Top-level isolation unit. Every user, link, and click belongs to a tenant.
    A tenant = a company / team using the platform.
    """
    __tablename__ = "tenants"

    id         = db.Column(db.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name       = db.Column(db.String(120), nullable=False)
    slug       = db.Column(db.String(60), unique=True, nullable=False)   # e.g. "acme-corp"
    plan       = db.Column(db.String(20), default="free")                # free/pro/enterprise
    is_active  = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)

    # Rate limit overrides per tenant (null = use plan defaults)
    rate_limit_per_min = db.Column(db.Integer, nullable=True)

    users  = db.relationship("User",  back_populates="tenant", cascade="all, delete")
    links  = db.relationship("Link",  back_populates="tenant", cascade="all, delete")

    def to_dict(self):
        return {
            "id":         str(self.id),
            "name":       self.name,
            "slug":       self.slug,
            "plan":       self.plan,
            "is_active":  self.is_active,
            "created_at": self.created_at.isoformat(),
        }


# ── User ───────────────────────────────────────────────────────────────────────

class User(db.Model):
    """
    Users always belong to exactly one tenant.
    Role 'admin' can manage tenant settings and see all links in the tenant.
    Role 'user' can only manage their own links.
    """
    __tablename__ = "users"

    id            = db.Column(db.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id     = db.Column(db.UUID(as_uuid=True), db.ForeignKey("tenants.id"), nullable=False)
    email         = db.Column(db.String(255), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name     = db.Column(db.String(120))
    role          = db.Column(db.String(20), default="user")   # admin | user
    is_active     = db.Column(db.Boolean, default=True)
    created_at    = db.Column(db.DateTime(timezone=True), default=utcnow)
    last_login_at = db.Column(db.DateTime(timezone=True), nullable=True)

    tenant = db.relationship("Tenant", back_populates="users")
    links  = db.relationship("Link",   back_populates="creator")

    # email must be unique WITHIN a tenant (different tenants can have same email)
    __table_args__ = (
        db.UniqueConstraint("tenant_id", "email", name="uq_user_tenant_email"),
        # Index for fast lookup during login
        db.Index("ix_users_tenant_email", "tenant_id", "email"),
    )

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def to_dict(self):
        return {
            "id":        str(self.id),
            "email":     self.email,
            "full_name": self.full_name,
            "role":      self.role,
        }


# ── Link ───────────────────────────────────────────────────────────────────────

class Link(db.Model):
    """
    Core entity. Every shortened URL lives here.
    alias is the short code (e.g. "gh3x9"). Must be unique globally (used in redirect).
    """
    __tablename__ = "links"

    id           = db.Column(db.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id    = db.Column(db.UUID(as_uuid=True), db.ForeignKey("tenants.id"), nullable=False)
    creator_id   = db.Column(db.UUID(as_uuid=True), db.ForeignKey("users.id"),   nullable=False)

    original_url = db.Column(db.Text, nullable=False)
    alias        = db.Column(db.String(80), unique=True, nullable=False)  # globally unique
    title        = db.Column(db.String(255), nullable=True)

    is_active    = db.Column(db.Boolean, default=True)
    expires_at   = db.Column(db.DateTime(timezone=True), nullable=True)   # null = never
    created_at   = db.Column(db.DateTime(timezone=True), default=utcnow)
    updated_at   = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    # Aggregated click count (denormalized for performance — updated by background job)
    click_count  = db.Column(db.BigInteger, default=0)

    tenant  = db.relationship("Tenant", back_populates="links")
    creator = db.relationship("User",   back_populates="links")
    clicks  = db.relationship("Click",  back_populates="link", cascade="all, delete")

    __table_args__ = (
        # Most frequent query: resolve alias → original_url
        db.Index("ix_links_alias", "alias"),
        # Tenant scoped listing
        db.Index("ix_links_tenant", "tenant_id", "created_at"),
        # Active + not expired links
        db.Index("ix_links_active", "alias", "is_active", "expires_at"),
    )

    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return utcnow() > self.expires_at

    def to_dict(self, base_url=""):
        return {
            "id":           str(self.id),
            "short_url":    f"{base_url}/{self.alias}",
            "original_url": self.original_url,
            "alias":        self.alias,
            "title":        self.title,
            "is_active":    self.is_active,
            "expires_at":   self.expires_at.isoformat() if self.expires_at else None,
            "click_count":  self.click_count,
            "created_at":   self.created_at.isoformat(),
        }


# ── Click ──────────────────────────────────────────────────────────────────────

class Click(db.Model):
    """
    Raw click event log. Every redirect writes one row here.
    This is the source of truth for analytics.
    Partitioning by clicked_at (range) is recommended in production (PostgreSQL 10+).
    """
    __tablename__ = "clicks"

    id         = db.Column(db.BigInteger, primary_key=True, autoincrement=True)
    link_id    = db.Column(db.UUID(as_uuid=True), db.ForeignKey("links.id"), nullable=False)
    tenant_id  = db.Column(db.UUID(as_uuid=True), nullable=False)   # denormalized for fast aggregations

    clicked_at  = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    ip_address  = db.Column(db.String(45), nullable=True)            # supports IPv6
    user_agent  = db.Column(db.Text, nullable=True)
    referer     = db.Column(db.Text, nullable=True)
    country     = db.Column(db.String(2), nullable=True)             # ISO 3166-1 alpha-2
    device_type = db.Column(db.String(20), nullable=True)            # desktop/mobile/tablet/bot

    link = db.relationship("Link", back_populates="clicks")

    __table_args__ = (
        # Most common analytics query: clicks per link in a time range
        db.Index("ix_clicks_link_time",   "link_id",   "clicked_at"),
        # Tenant-level analytics
        db.Index("ix_clicks_tenant_time", "tenant_id", "clicked_at"),
    )
