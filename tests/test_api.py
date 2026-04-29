"""
Test suite for SmartLink API.

Run:
    pytest tests/ -v --cov=app --cov-report=term-missing

The tests use an in-memory SQLite database (no Docker needed for tests).
"""

import pytest
import uuid
from app import create_app, db as _db
from app.models import Tenant, User, Link


# ─── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def app():
    """Create test Flask app with SQLite (fast, no external deps)."""
    test_app = create_app()
    test_app.config.update({
        "TESTING":                  True,
        "SQLALCHEMY_DATABASE_URI":  "sqlite:///:memory:",
        "JWT_SECRET_KEY":           "test-secret",
        "WTF_CSRF_ENABLED":         False,
        "RATELIMIT_ENABLED":        False,   # disable rate limiting in tests
    })
    with test_app.app_context():
        _db.create_all()
        yield test_app
        _db.drop_all()


@pytest.fixture(scope="session")
def client(app):
    return app.test_client()


@pytest.fixture(scope="session")
def db(app):
    return _db


@pytest.fixture(scope="session")
def registered_tenant(client):
    """Register a tenant + admin user. Returns response JSON."""
    resp = client.post("/api/v1/auth/register", json={
        "tenant_name": "Acme Corp",
        "tenant_slug": "acme-corp",
        "email":       "admin@acme.com",
        "password":    "Secure123",
        "full_name":   "Acme Admin",
    })
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


@pytest.fixture(scope="session")
def admin_headers(registered_tenant):
    """Authorization headers for the admin user."""
    token = registered_tenant["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def created_link(client, admin_headers):
    """Create a link and return its data."""
    resp = client.post("/api/v1/links/", json={
        "original_url": "https://example.com/a-very-long-url",
        "title":        "Example Link",
    }, headers=admin_headers)
    assert resp.status_code == 201
    return resp.get_json()["link"]


# ─── Auth Tests ────────────────────────────────────────────────────────────────

class TestAuth:

    def test_register_success(self, registered_tenant):
        assert "access_token"  in registered_tenant
        assert "refresh_token" in registered_tenant
        assert registered_tenant["user"]["role"] == "admin"
        assert registered_tenant["tenant"]["slug"] == "acme-corp"

    def test_register_duplicate_slug(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "tenant_name": "Acme Corp 2",
            "tenant_slug": "acme-corp",   # duplicate
            "email":       "other@acme.com",
            "password":    "Secure123",
            "full_name":   "Other Admin",
        })
        assert resp.status_code == 409

    def test_register_invalid_email(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "tenant_name": "NewCo",
            "tenant_slug": "newco",
            "email":       "not-an-email",
            "password":    "Secure123",
            "full_name":   "New Admin",
        })
        assert resp.status_code == 400

    def test_register_weak_password(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "tenant_name": "WeakCo",
            "tenant_slug": "weakco",
            "email":       "admin@weakco.com",
            "password":    "short",   # too short, no uppercase, no digit
            "full_name":   "Weak Admin",
        })
        assert resp.status_code == 400

    def test_login_success(self, client):
        resp = client.post("/api/v1/auth/login", json={
            "tenant_slug": "acme-corp",
            "email":       "admin@acme.com",
            "password":    "Secure123",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert "access_token"  in data
        assert "refresh_token" in data

    def test_login_wrong_password(self, client):
        resp = client.post("/api/v1/auth/login", json={
            "tenant_slug": "acme-corp",
            "email":       "admin@acme.com",
            "password":    "WrongPass1",
        })
        assert resp.status_code == 401

    def test_login_wrong_tenant(self, client):
        resp = client.post("/api/v1/auth/login", json={
            "tenant_slug": "nonexistent",
            "email":       "admin@acme.com",
            "password":    "Secure123",
        })
        assert resp.status_code == 401

    def test_me_authenticated(self, client, admin_headers):
        resp = client.get("/api/v1/auth/me", headers=admin_headers)
        assert resp.status_code == 200
        assert resp.get_json()["email"] == "admin@acme.com"

    def test_me_unauthenticated(self, client):
        resp = client.get("/api/v1/auth/me")
        assert resp.status_code == 401

    def test_refresh_token(self, client, registered_tenant):
        refresh = registered_tenant["refresh_token"]
        resp = client.post("/api/v1/auth/refresh", headers={
            "Authorization": f"Bearer {refresh}"
        })
        assert resp.status_code == 200
        assert "access_token" in resp.get_json()


# ─── Link Tests ────────────────────────────────────────────────────────────────

class TestLinks:

    def test_create_link_success(self, created_link):
        assert "alias"        in created_link
        assert "short_url"    in created_link
        assert "original_url" in created_link
        assert created_link["original_url"] == "https://example.com/a-very-long-url"

    def test_create_link_no_auth(self, client):
        resp = client.post("/api/v1/links/", json={"original_url": "https://example.com"})
        assert resp.status_code == 401

    def test_create_link_invalid_url(self, client, admin_headers):
        resp = client.post("/api/v1/links/", json={
            "original_url": "not-a-url"
        }, headers=admin_headers)
        assert resp.status_code == 400

    def test_create_link_custom_alias(self, client, admin_headers):
        resp = client.post("/api/v1/links/", json={
            "original_url": "https://github.com",
            "alias":        "mygithub",
        }, headers=admin_headers)
        assert resp.status_code == 201
        assert resp.get_json()["link"]["alias"] == "mygithub"

    def test_create_link_duplicate_alias(self, client, admin_headers):
        resp = client.post("/api/v1/links/", json={
            "original_url": "https://example.com",
            "alias":        "mygithub",   # already created above
        }, headers=admin_headers)
        assert resp.status_code == 409

    def test_list_links(self, client, admin_headers):
        resp = client.get("/api/v1/links/", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.get_json()
        assert "links" in data
        assert data["total"] >= 1

    def test_get_link(self, client, admin_headers, created_link):
        link_id = created_link["id"]
        resp = client.get(f"/api/v1/links/{link_id}", headers=admin_headers)
        assert resp.status_code == 200

    def test_update_link(self, client, admin_headers, created_link):
        link_id = created_link["id"]
        resp = client.patch(f"/api/v1/links/{link_id}", json={
            "title": "Updated Title"
        }, headers=admin_headers)
        assert resp.status_code == 200
        assert resp.get_json()["link"]["title"] == "Updated Title"

    def test_delete_link(self, client, admin_headers):
        # Create a throwaway link then delete it
        create_resp = client.post("/api/v1/links/", json={
            "original_url": "https://delete-me.com"
        }, headers=admin_headers)
        link_id = create_resp.get_json()["link"]["id"]

        del_resp = client.delete(f"/api/v1/links/{link_id}", headers=admin_headers)
        assert del_resp.status_code == 200

        # Confirm it's gone
        get_resp = client.get(f"/api/v1/links/{link_id}", headers=admin_headers)
        assert get_resp.status_code == 404


# ─── Redirect Tests ────────────────────────────────────────────────────────────

class TestRedirect:

    def test_redirect_follows(self, client, created_link):
        alias = created_link["alias"]
        resp = client.get(f"/{alias}", follow_redirects=False)
        assert resp.status_code == 301
        assert resp.headers["Location"] == "https://example.com/a-very-long-url"

    def test_redirect_unknown_alias(self, client):
        resp = client.get("/alias-that-does-not-exist")
        assert resp.status_code == 404

    def test_redirect_increments_click_count(self, client, created_link, admin_headers, db):
        alias   = created_link["alias"]
        link_id = created_link["id"]

        # Hit the link 3 times
        for _ in range(3):
            client.get(f"/{alias}", follow_redirects=False)

        # Verify click_count increased
        link = Link.query.get(link_id)
        assert link.click_count >= 3


# ─── Analytics Tests ───────────────────────────────────────────────────────────

class TestAnalytics:

    def test_overview(self, client, admin_headers):
        resp = client.get("/api/v1/analytics/overview", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.get_json()
        assert "total_links"  in data
        assert "total_clicks" in data
        assert "top_links"    in data

    def test_link_analytics(self, client, admin_headers, created_link):
        link_id = created_link["id"]
        resp = client.get(f"/api/v1/analytics/links/{link_id}", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.get_json()
        assert "daily_clicks"      in data
        assert "device_breakdown"  in data
        assert "top_referers"      in data

    def test_timeseries(self, client, admin_headers):
        resp = client.get("/api/v1/analytics/timeseries", headers=admin_headers)
        assert resp.status_code == 200
        assert "timeseries" in resp.get_json()

    def test_analytics_cross_tenant_denied(self, client):
        """
        Register a second tenant and verify they cannot see the first tenant's links.
        This is the most critical security test.
        """
        # Register second tenant
        reg = client.post("/api/v1/auth/register", json={
            "tenant_name": "Evil Corp",
            "tenant_slug": "evil-corp",
            "email":       "evil@corp.com",
            "password":    "EvilPass1",
            "full_name":   "Evil Admin",
        })
        evil_token = reg.get_json()["access_token"]
        evil_headers = {"Authorization": f"Bearer {evil_token}"}

        # Try to access acme's link analytics
        acme_link = Link.query.filter_by(title="Example Link").first()
        resp = client.get(
            f"/api/v1/analytics/links/{acme_link.id}",
            headers=evil_headers
        )
        # Must return 404 (not found for this tenant) — not 403 to avoid leaking existence
        assert resp.status_code in (403, 404)
