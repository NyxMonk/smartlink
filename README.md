# SmartLink — Cloud-Native Multi-Tenant Link Management Platform

> Python · Flask · PostgreSQL · Redis · Docker 

---

## ✨ Features
- URL Shortening
- Analytics Dashboard
- JWT Authentication
- Multi-Tenant Architecture
- Dockerized Deployment
  
## 1. Architecture Overview

### Design Decision: Modular Monolith (not Microservices)

- All the logical separation of microservices (each module = independent concern)
- Zero network-hop overhead between services
- One deploy unit → simpler CI/CD, easier debugging
- Easy to extract into microservices later if traffic demands it

The only place we'd split into a separate service immediately is a **Click Worker**
(async processor for click events), because it has different scaling needs than the API.

### System Architecture Diagram

```
                        ┌─────────────────────────────────────────────┐
                        │              INTERNET                       │
                        └──────────────────┬──────────────────────────┘
                                           │
                        ┌──────────────────▼──────────────────────────┐
                        │         Kubernetes Ingress (Nginx)          │
                        │    TLS termination · Rate limiting          │
                        └──────────────────┬──────────────────────────┘
                                           │
              ┌────────────────────────────▼──────────────────────────────┐
              │              smartlink-api  (3–20 pods, HPA)             │
              │                                                           │
              │  ┌─────────────┐  ┌──────────────┐  ┌────────────────┐  │
              │  │  /api/auth  │  │  /api/links  │  │ /api/analytics │  │
              │  └──────┬──────┘  └──────┬───────┘  └───────┬────────┘  │
              │         │                │                   │           │
              │  ┌──────▼────────────────▼───────────────────▼────────┐  │
              │  │              Flask Application Core                 │  │
              │  │     JWT Middleware · Rate Limiter · ORM (SQLAlchemy)│  │
              │  └──────┬──────────────────────────────────────────────┘  │
              └─────────┼────────────────────────────────────────────────┘
                        │
           ┌────────────┴─────────────┐
           │                          │
  ┌────────▼────────┐       ┌─────────▼─────────┐
  │   PostgreSQL    │       │      Redis          │
  │  (StatefulSet)  │       │   (Deployment)     │
  │                 │       │                    │
  │ tenants         │       │ Link cache (5min)  │
  │ users           │       │ Rate limit buckets │
  │ links           │       │ Click queue (prod) │
  │ clicks          │       │                    │
  └─────────────────┘       └────────────────────┘
```

### Request Flow (End-to-End)

#### A. Creating a Short Link

```
Client → POST /api/v1/links/
  │
  ├─ [Ingress] TLS termination, global rate limit check
  ├─ [Flask] JWT middleware extracts tenant_id + user_id + role from token
  ├─ [links.py] Validate URL, generate or validate alias
  ├─ [PostgreSQL] INSERT into links table
  └─ [Response] 201 Created with short_url
```

#### B. Resolving a Short Link (Hot Path)

```
User clicks lnk.yourdomain.com/gh3x9
  │
  ├─ [Ingress] Rate limit check (redirect zone = 100 req/min per IP)
  ├─ [redirect.py] cache_get("link:gh3x9")
  │     ├─ HIT  → validate expiry → 301 Redirect  [~0.5ms]
  │     └─ MISS → PostgreSQL query → cache_set → 301 Redirect  [~5ms]
  └─ [Click recording] INSERT into clicks + UPDATE links.click_count
```

#### C. Analytics Query

```
Client → GET /api/v1/analytics/links/{id}?start=2024-01-01&end=2024-01-31
  │
  ├─ [Flask] JWT validation (must be same tenant as link)
  ├─ [analytics.py] SQL GROUP BY date_trunc('day', clicked_at) 
  └─ [Response] JSON: daily_clicks[], device_breakdown[], top_referers[]
```

---

## 2. Multi-Tenancy Implementation

**Strategy: Row-Based (tenant_id column)**

Every table that contains tenant-specific data has a `tenant_id UUID NOT NULL` column.

| Strategy          | Pros                                | Cons                          | Our Choice? |
|-------------------|-------------------------------------|-------------------------------|-------------|
| DB per tenant     | Perfect isolation, easy backup      | Ops nightmare at 1000 tenants | ✗           |
| Schema per tenant | Good isolation, one DB              | Complicated migrations        | ✗           |
| Row-based         | Simple, scales to millions tenants  | Requires careful app-layer    | ✅           |

**How isolation is enforced:**
1. JWT token embeds `tenant_id` — extracted on every request
2. Every DB query is filtered: `.filter_by(tenant_id=tenant_id)`
3. Optional: PostgreSQL Row-Level Security (see `init.sql`) for defense-in-depth
4. NetworkPolicy ensures only API pods reach the database

**Security test** (see `tests/test_api.py::TestAnalytics::test_analytics_cross_tenant_denied`):
Tenant B cannot access Tenant A's links — they get 404, not the data.

---

## 3. Database Schema

```
tenants
───────
id (PK UUID) | name | slug (UNIQUE) | plan | is_active | rate_limit_per_min | created_at

users
─────
id (PK UUID) | tenant_id (FK→tenants) | email | password_hash | full_name
role (admin|user) | is_active | created_at | last_login_at
UNIQUE(tenant_id, email)   ← same email allowed across different tenants

links
─────
id (PK UUID) | tenant_id (FK→tenants) | creator_id (FK→users)
original_url | alias (GLOBALLY UNIQUE) | title | is_active
expires_at (nullable) | click_count (denormalized) | created_at | updated_at

clicks
──────
id (PK BIGSERIAL) | link_id (FK→links) | tenant_id (denormalized, no JOIN needed)
clicked_at | ip_address | user_agent | referer | country | device_type
```

### Index Strategy (Why Each Index Exists)

| Index | Query it serves | Without it |
|-------|----------------|-----------|
| `ix_links_alias` | `SELECT * FROM links WHERE alias = 'gh3x9'` — every redirect | Full table scan on every click |
| `ix_links_tenant (tenant_id, created_at)` | List links for a tenant, paginated | Full scan filtered in memory |
| `ix_clicks_link_time (link_id, clicked_at)` | Analytics: clicks per link in date range | Slow sequential scan |
| `ix_clicks_tenant_time (tenant_id, clicked_at)` | Tenant overview dashboard | Join + scan on millions of rows |
| `uq_user_tenant_email` | Login lookup + uniqueness | Could allow duplicate emails |

---

## 4. Redis Caching Strategy

```
Key pattern       │ Value              │ TTL    │ Purpose
──────────────────┼────────────────────┼────────┼──────────────────────────────
link:{alias}      │ JSON (url+meta)    │ 5 min  │ Hot path: redirect resolution
ratelimit:{ip}    │ counter (integer)  │ 60 sec │ Flask-Limiter rate buckets
```

**Why 5-minute TTL for links?**
- Short enough: if a link is deactivated, it stops working within 5 minutes
- Long enough: a popular link getting 1000 req/min saves 5000 DB queries per cache lifetime
- On explicit update/delete: we call `cache_delete("link:{alias}")` immediately

**Graceful degradation**: If Redis goes down, every function has a try/except and falls
back to direct DB queries. The app stays functional — just slower.

---

## 5. Security

### JWT Implementation
- Access token: **1 hour** — short window limits damage if stolen
- Refresh token: **7 days** — user stays logged in without re-entering password
- Claims embedded: `user_id`, `tenant_id`, `role`, `email`
  - Avoids a DB lookup on every request (the token IS the user session)
- Secret: 64-character random hex, stored as Kubernetes Secret (not in code)

### Preventing Abuse
| Threat | Mitigation |
|--------|-----------|
| Brute force login | 10 req/min rate limit on `/auth/*` endpoints |
| Link spam | 60 req/min per user on link creation |
| DDoS on redirects | Nginx rate limit: 100 req/min per IP at ingress level |
| Cross-tenant access | tenant_id in JWT + DB filter on every query |
| SQL injection | SQLAlchemy ORM with parameterized queries |
| Weak passwords | Enforced: 8+ chars, uppercase, digit |

---

## 6. Local Development

### Prerequisites
- Docker + Docker Compose
- Python 3.12+

### Quick Start

```bash
# 1. Clone and set up environment
git clone <repo>
cd smartlink
cp .env.example .env

# 2. Start all services
docker compose up -d

# 3. Run tests (no Docker needed for tests — uses SQLite)
pip install -r requirements.txt
pytest tests/ -v --cov=app

# 4. Hit the API
curl -X POST http://localhost/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{
    "tenant_name": "My Company",
    "tenant_slug": "my-company",
    "email": "admin@mycompany.com",
    "password": "Secure123",
    "full_name": "Admin User"
  }'

# 5. Use the returned access_token:
export TOKEN="<access_token from above>"

# 6. Create a short link
curl -X POST http://localhost/api/v1/links/ \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"original_url": "https://github.com", "alias": "gh"}'

# 7. Redirect (open in browser or curl -L)
curl -L http://localhost/gh

# 8. View analytics
curl http://localhost/api/v1/analytics/overview \
  -H "Authorization: Bearer $TOKEN"
```

### Kubernetes Deployment

```bash
# 1. Build and push image
docker build -t your-registry/smartlink-api:v1.0.0 .
docker push your-registry/smartlink-api:v1.0.0

# 2. Create namespace + secrets
kubectl apply -f k8s/api-deployment.yaml
kubectl apply -f k8s/stateful-services.yaml
kubectl apply -f k8s/ingress.yaml

# 3. Run DB migrations (one-time job)
kubectl run db-init --image=your-registry/smartlink-api:v1.0.0 \
  --restart=Never --env-from=secret/smartlink-secrets \
  -- python -c "from run import app, db; app.app_context().push(); db.create_all()"

# 4. Watch rollout
kubectl rollout status deployment/smartlink-api -n smartlink

# 5. Scale manually (HPA does this automatically based on CPU)
kubectl scale deployment smartlink-api --replicas=5 -n smartlink
```

---

## 7. Complete API Reference

### Auth

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/api/v1/auth/register` | None | Create new tenant + admin |
| POST | `/api/v1/auth/login` | None | Login, get JWT tokens |
| POST | `/api/v1/auth/refresh` | Refresh JWT | Rotate access token |
| GET | `/api/v1/auth/me` | JWT | Get current user profile |
| POST | `/api/v1/auth/users` | JWT (admin) | Create user in tenant |

### Links

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/api/v1/links/` | JWT | Create short link |
| GET | `/api/v1/links/` | JWT | List links (paginated) |
| GET | `/api/v1/links/{id}` | JWT | Get single link |
| PATCH | `/api/v1/links/{id}` | JWT | Update link |
| DELETE | `/api/v1/links/{id}` | JWT | Delete link |

### Redirect

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| GET | `/{alias}` | None | Resolve and redirect |

### Analytics

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| GET | `/api/v1/analytics/overview` | JWT | Tenant-wide summary |
| GET | `/api/v1/analytics/links/{id}` | JWT | Per-link detailed stats |
| GET | `/api/v1/analytics/timeseries` | JWT | Daily clicks time-series |

Query params for analytics: `?start=2024-01-01T00:00:00Z&end=2024-01-31T23:59:59Z`

---

## 8. Advanced Features (Recruiter Differentiators)

### Feature 1: QR Code Generation
Every short link automatically gets a QR code endpoint:
```
GET /{alias}/qr  → returns PNG image
```
Implementation: `pip install qrcode[pil]` — 10 lines of code, huge UX value.
Useful for print campaigns, restaurant menus, event posters.

### Feature 2: Link-in-Bio Pages (Multi-link Pages)
Instead of just one URL, a "bio page" alias shows a branded page with multiple links:
```json
POST /api/v1/pages  →  { "alias": "john", "links": [...] }
GET /john           →  HTML page with all links (like Linktree)
```
This transforms SmartLink from a utility into a SaaS product.

### Feature 3: Webhook Notifications
Tenants register a webhook URL; SmartLink posts a JSON payload on every click:
```json
POST https://tenant-server.com/webhook
{ "event": "click", "alias": "gh3x9", "country": "IN", "device": "mobile" }
```
Implementation: Redis queue + Celery worker for async delivery with retry logic.
This enables real-time dashboards, CRM integrations, and marketing automation.

---

## 9. Production Checklist

- [ ] Replace `db.create_all()` with Alembic migrations (`flask db migrate`)
- [ ] Set `JWT_SECRET_KEY` to 64-char random hex in Kubernetes Secrets
- [ ] Configure cert-manager for automatic TLS certificates
- [ ] Set up PostgreSQL backups (pg_dump cron or managed DB like RDS/Cloud SQL)
- [ ] Add Prometheus metrics endpoint (`/metrics`) + Grafana dashboard
- [ ] Configure Sentry for error tracking
- [ ] Add Celery + Redis for async click processing (removes DB write from redirect path)
- [ ] Enable PostgreSQL RLS (Row Level Security) for defense-in-depth
- [ ] Partition `clicks` table by month for tables exceeding 100M rows
- [ ] Set `POSTGRES_PASSWORD` as a proper Kubernetes Secret (not hardcoded)
