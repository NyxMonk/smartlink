-- SmartLink — PostgreSQL Initial Schema
-- Run this ONCE on a fresh database.
-- For production, use Alembic (Flask-Migrate) for versioned migrations.

-- ── Extensions ─────────────────────────────────────────────────────────────────
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ── Tenants ────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS tenants (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name                VARCHAR(120) NOT NULL,
    slug                VARCHAR(60)  NOT NULL UNIQUE,
    plan                VARCHAR(20)  NOT NULL DEFAULT 'free',
    is_active           BOOLEAN      NOT NULL DEFAULT TRUE,
    rate_limit_per_min  INTEGER,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- ── Users ──────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id             UUID        PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id      UUID        NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    email          VARCHAR(255) NOT NULL,
    password_hash  VARCHAR(255) NOT NULL,
    full_name      VARCHAR(120),
    role           VARCHAR(20)  NOT NULL DEFAULT 'user',
    is_active      BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    last_login_at  TIMESTAMPTZ,

    CONSTRAINT uq_user_tenant_email UNIQUE (tenant_id, email)
);

-- Composite index: most common query is login (tenant_id + email)
CREATE INDEX ix_users_tenant_email ON users(tenant_id, email);

-- ── Links ──────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS links (
    id           UUID         PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id    UUID         NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    creator_id   UUID         NOT NULL REFERENCES users(id)   ON DELETE CASCADE,
    original_url TEXT         NOT NULL,
    alias        VARCHAR(80)  NOT NULL UNIQUE,   -- globally unique short code
    title        VARCHAR(255),
    is_active    BOOLEAN      NOT NULL DEFAULT TRUE,
    expires_at   TIMESTAMPTZ,                    -- NULL means never expires
    click_count  BIGINT       NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- Hottest query: resolve alias → original_url (every click)
CREATE UNIQUE INDEX ix_links_alias     ON links(alias);
-- Tenant-scoped listing, sorted by newest
CREATE        INDEX ix_links_tenant    ON links(tenant_id, created_at DESC);
-- Efficient active + non-expired check
CREATE        INDEX ix_links_active    ON links(alias, is_active, expires_at);

-- Auto-update updated_at via trigger
CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER links_updated_at
    BEFORE UPDATE ON links
    FOR EACH ROW EXECUTE FUNCTION update_updated_at();

-- ── Clicks ─────────────────────────────────────────────────────────────────────
-- High-volume append-only table.
-- PRODUCTION: partition by clicked_at (monthly) using PostgreSQL declarative partitioning.
CREATE TABLE IF NOT EXISTS clicks (
    id          BIGSERIAL    PRIMARY KEY,
    link_id     UUID         NOT NULL REFERENCES links(id) ON DELETE CASCADE,
    tenant_id   UUID         NOT NULL,           -- denormalized: avoids JOIN in analytics
    clicked_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    ip_address  VARCHAR(45),
    user_agent  TEXT,
    referer     TEXT,
    country     CHAR(2),                         -- ISO 3166-1 alpha-2
    device_type VARCHAR(20)
);

-- Analytics queries: clicks per link in time range
CREATE INDEX ix_clicks_link_time   ON clicks(link_id,   clicked_at DESC);
-- Tenant-level time-series (no join needed)
CREATE INDEX ix_clicks_tenant_time ON clicks(tenant_id, clicked_at DESC);

-- ── Example row-level security (optional PostgreSQL RLS) ────────────────────────
-- If you want the DB itself to enforce tenant isolation (defense in depth):
-- ALTER TABLE links ENABLE ROW LEVEL SECURITY;
-- CREATE POLICY tenant_isolation ON links
--     USING (tenant_id = current_setting('app.current_tenant')::UUID);
-- Then in your Flask code: SET LOCAL app.current_tenant = '<tenant_id>';

-- ── Seed: create a platform admin tenant ──────────────────────────────────────
-- (remove in CI/prod pipelines — use proper seed scripts)
INSERT INTO tenants (name, slug, plan) VALUES ('Platform', 'platform', 'enterprise')
ON CONFLICT DO NOTHING;
