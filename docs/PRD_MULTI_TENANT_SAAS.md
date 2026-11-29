# Product Requirements Document (PRD): Tabbycat Multi-Tenant SaaS Platform

**Document Status:** Active / Implemented on `feature/my-feature`  
**Last Updated:** 2026-11-29  
**Target Release:** Multi-Tenant SaaS v1.0  
**Related Engineering Docs:** [PROJECT_MASTER_DOCUMENTATION.md](file:///f:/tabbycat/docs/PROJECT_MASTER_DOCUMENTATION.md)

---

## 1. Executive Summary

The **Tabbycat Multi-Tenant SaaS Platform** extends the open-source Tabbycat debate tournament tabulation engine into a scalable, isolated, multi-tenant Software-as-a-Service (SaaS) platform.

The primary goal is to allow multiple debate organizations (e.g., NSUDC, DUDS, EBDP) to independently host, manage, and brand their tournaments on dedicated subdomains (`<slug>.tabbycatbd.com` / `<slug>.shebafi.xyz`) or custom domains (`nsudc.org`), while preserving 100% upstream compatibility with Tabbycat's core tabulation, draw generation, and ballot engine.

---

## 2. Target Personas

| Persona | Description | Primary Needs |
| :--- | :--- | :--- |
| **Organization Admin (Tenant Owner)** | Debate society president or tab director | Self-serve onboarding, tournament creation, custom domain setup, team/adjudicator management, billing/plan upgrades. |
| **Site Manager (Sub-Admin)** | Co-tabber or assistant appointed by the Tenant Owner | Access to manage specific organization tournaments without full billing/owner privileges. |
| **Platform SuperAdmin** | SaaS platform operator | Platform-wide metrics, tenant suspension/activation, manual payment verification (bKash/Nagad/Rocket/Bank), tournament lifecycle oversight. |
| **Tournament Participant / Public** | Debaters, adjudicators, spectators | Fast, reliable access to public tabs, standings, draws, and real-time WebSocket updates scoped to their tournament. |

---

## 3. Enlisted Features & Functional Requirements

### 3.1 Multi-Tenant Architecture & Isolation (`tenants`, `tournaments`, `api`)
* **FR-1.1 Domain & Subdomain Resolution (`tenants.middleware.TenantMiddleware`)**
  * Resolve `request.tenant` from incoming `HTTP_HOST` via custom domain lookup (`Tenant.objects.filter(custom_domain=host)`) or subdomain slug (`<slug>.<base_domain>`).
  * Support multi-tenant base domains including `tabbycatbd.com`, `shebafi.xyz`, and local development hosts (`localhost:8000`).
* **FR-1.2 Portal Isolation & Base Domain Enforcement**
  * Isolate tenant portals so that tournaments belonging to Organization A cannot be accessed, listed, or modified from Organization B's domain or the base domain.
  * Enforce tenant isolation in `TournamentFromUrlMixin` on the base domain and in API views/mixins (`tabbycat/api/mixins.py`, `tabbycat/api/views.py`).
* **FR-1.3 WebSocket Tenant Resolution**
  * Resolve tenant context for ASGI/Django Channels WebSocket connections (`tabbycat/run-asgi.py`, `tabbycat/venues/consumers.py`) so real-time venue/draw updates remain strictly isolated per tenant.
* **FR-1.4 Admin Database Editing with Guardrails**
  * Restore Django Admin database editing capabilities for tenants while restricting unauthorized changes to protected tournament fields (e.g., tournament name and format restrictions in `tabbycat/tournaments/admin.py` and `tabbycat/utils/admin.py`).

### 3.2 Client Organization Portal & Onboarding (`accounts`)
* **FR-2.1 Self-Serve Registration (`/accounts/register/`)**
  * Organizations register an account, create a tenant portal, and automatically receive a default Free Starter subscription plan.
* **FR-2.2 Organization Dashboard (`/accounts/dashboard/`)**
  * View active/expired tournaments, launch tournament admin consoles on tenant subdomains, manage Site Managers, configure custom domains with DNS instructions, and select organization timezones (`TimezoneMiddleware`).

### 3.3 Tournament Lifecycle & Expiration (`tournaments`)
* **FR-3.1 Tournament Creation & Uniqueness**
  * Enforce unique tournament naming and track `created_at` and `expires_at` timestamps (`0016_add_created_at_expires_at_unique_name.py`).
* **FR-3.2 Automated Expiration Management**
  * Provide management command `deactivate_expired_tournaments` (`tabbycat/tournaments/management/commands/deactivate_expired_tournaments.py`) to automatically deactivate tournaments past their `expires_at` date.

### 3.4 Subscription Billing, Quotas & Limit Enforcement (`billing`)
* **FR-4.1 Configurable Subscription Plans**
  * Support tiered plans (e.g., Free Starter, Pro Circuit, Enterprise) with quotas for `max_tournaments`, `max_teams_per_tournament`, `max_custom_domains`, `sms_enabled`, and `monthly_sms_credits`.
* **FR-4.2 Real-Time Quota Enforcement (`tabbycat/tenants/limits.py`)**
  * Enforce limits before tournament creation, team additions, custom domain binding, and SMS dispatch.
* **FR-4.3 Manual Payment Verification Queue**
  * Support local payment methods (bKash, Nagad, Rocket, Bank) with Transaction ID (`TrxID`) submission into a `PENDING` queue for SuperAdmin approval.

### 3.5 SuperAdmin Platform Console (`superadmin`)
* **FR-5.1 Platform Operations Dashboard (`/superadmin/`)**
  * Display total organizations, active subscriptions, total tournaments, and pending payment verifications.
  * Allow SuperAdmins to toggle tenant active/suspended status, adjust plans, and approve/reject payments.

### 3.6 Modern Compact UI (`static/css/modern_compact_ui.css`, `templates/`)
* **FR-6.1 Responsive Modern UI**
  * Introduce `modern_compact_ui.css` and updated templates (`base.html`, `top_nav_base.html`, `footer.html`, `landing/index.html`, `create_tournament.html`, `accounts/*`, `billing/*`, `superadmin/*`) for a cleaner, compact, mobile-friendly tournament management experience.

### 3.7 Deployment, Infrastructure & DevOps (`Docker`, `Render`, `settings`)
* **FR-7.1 Split Dev/Prod Docker Setup**
  * Provide `Dockerfile.dev`, `Dockerfile.prod`, `docker-compose.yml`, and `docker-compose.prod.yml` with database wait logic and Gunicorn configuration (`config/gunicorn.conf.py`).
* **FR-7.2 Render Cloud Deployment (`render.yaml`, `bin/render-compile.sh`)**
  * Support multi-service Render deployment (web, ASGI/worker, PostgreSQL, Redis) with `requirements.txt` for fast pip installs and `tabbycat/settings/render.py`.
* **FR-7.3 Session, Cache & Fallback Resilience (`tabbycat/settings/docker.py`, `render.py`)**
  * Configure `cached_db` session engine, fallback Redis URL parsing, and in-memory cache/channel fallbacks when Redis is unavailable.
  * Disable `SECURE_SSL_REDIRECT` where needed to prevent ASGI redirect loops on Render while preserving secure cookies.
* **FR-7.4 Automated Superuser Setup**
  * Provide `setup_admin_superuser` and `ensure_superuser` management commands for zero-touch admin bootstrapping in containerized/cloud environments.

---

## 4. Non-Functional Requirements

| Category | Requirement |
| :--- | :--- |
| **Security & Isolation** | Zero cross-tenant data leakage across HTTP, REST API, Django Admin, and WebSocket channels. |
| **Upstream Compatibility** | Core Tabbycat apps (`draw`, `results`, `standings`, `breakqual`) remain decoupled from SaaS billing/tenant logic. |
| **Performance** | `cached_db` sessions and optional Redis caching; static files served efficiently in production. |
| **Reliability** | Graceful fallback to in-memory channels/cache if Redis is unreachable; automated DB readiness checks in Docker. |

---

## 5. Verification & Acceptance Criteria

- [x] Tenant middleware unit tests (`tabbycat/tenants/tests.py`) pass for subdomain, custom domain, and `shebafi.xyz` isolation.
- [x] `TournamentFromUrlMixin` blocks cross-tenant access on base and tenant domains.
- [x] Expired tournaments are deactivated via `python manage.py deactivate_expired_tournaments`.
- [x] Docker dev/prod builds and Render `render-compile.sh` complete with automated superuser setup.
