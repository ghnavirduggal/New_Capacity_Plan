# Capacity Plan: Architecture & Security Design

> **Status legend:** ✅ implemented in this repo and tested · 🟡 partially implemented / configured but not yet wired · 📋 planned (deployment / platform work)

## 1. What the system does

Capacity Plan turns a contact-centre demand forecast (calls per interval, AHT) into a
staffing plan. It works out agents per interval with **Erlang C**, applies an occupancy cap and
shrinkage, and rolls the result up into daily hours, weekly **required FTE** and the gap against
current headcount.

Users are organised by **tenant** (organisation) → **planning group** (site, line of business or
queue group). Each person has a role per planning group:

| Role | Can do |
|---|---|
| `capacity.viewer` | Read plans and forecasts; use the calculator |
| `capacity.planner` | Viewer + create/update forecasts and plans; delete their own |
| `capacity.admin` | Planner + delete any plan in the group; read the tenant audit log |

## 2. High-level architecture

```mermaid
flowchart LR
  U[User browser] -->|HTTPS / TLS 1.2+| EDGE[CDN + WAF<br/>DDoS, bot & rate rules]
  EDGE -->|static assets| SPA[(React SPA<br/>object storage / nginx)]
  EDGE -->|/api/*| GW[API gateway / ingress<br/>TLS, JWT pre-check, quotas]
  U <-->|OIDC Auth Code + PKCE| IDP[Identity provider<br/>Entra ID / Okta / Keycloak<br/>MFA + Conditional Access]
  GW -->|mTLS, private network| API[FastAPI service<br/>containers, non-root, read-only FS]
  API -->|JWKS fetch| IDP
  API -->|TLS, verify-full<br/>role: capacity_app| DB[(PostgreSQL<br/>RLS FORCED<br/>encrypted at rest)]
  API --> LOG[Central logs / SIEM]
  DB --> LOG
  API -.->|secrets at runtime| KV[Secrets manager / KMS]
  CI[CI/CD pipeline<br/>SAST, SCA, secrets scan,<br/>image scan, signing] -->|signed images| REG[Container registry]
  REG --> API
```

**Tech stack**

| Layer | Choice |
|---|---|
| Frontend | React 19 + TypeScript + Vite, Recharts, `oidc-client-ts` |
| API | Python 3.12+, FastAPI, Pydantic v2, PyJWT |
| Database | PostgreSQL 15+ with Row-Level Security |
| Identity | Any OIDC provider (the choice is open; see §9) |
| Runtime | Containers (Kubernetes / ECS / Azure Container Apps / Cloud Run) |

## 3. Request lifecycle: every GET, POST, PUT and DELETE

Every request crosses the same checks in order. A failure at any step stops the request (fail closed).

```mermaid
sequenceDiagram
  participant B as Browser
  participant W as WAF / Gateway
  participant A as API
  participant D as PostgreSQL
  B->>W: HTTPS request + Bearer access token
  W->>W: TLS, WAF rules, IP/tenant rate limit, size limit
  W->>A: forward (private network)
  A->>A: Trusted host · body-size limit · rate limit · request ID
  A->>A: Verify JWT (signature via JWKS, iss, aud, exp, alg allow-list)
  A->>A: RBAC: endpoint's minimum role (viewer / planner)
  A->>A: Pydantic schema validation (types, ranges, lengths)
  A->>D: BEGIN; SELECT app.begin_request(iss, sub)
  D->>D: Resolve active user → SET LOCAL app.user_id / app.tenant_id
  A->>D: parameterised queries only
  D->>D: RLS: RESTRICTIVE tenant policy AND per-command group-role policy
  D->>D: Triggers: immutable ownership columns, append-only audit row
  A->>D: COMMIT (context cleared automatically)
  A-->>B: JSON + security headers + X-Request-ID
```

The API checks the role and the **database re-checks it independently**. A bug in the API code,
a missing `WHERE` clause or a forgotten decorator cannot expose another tenant's or group's data.

## 4. Security controls by layer

### 4.1 Client (browser)
| Control | Status |
|---|---|
| OIDC **Authorization Code + PKCE** (public client; no secret in the browser) | ✅ `frontend/src/auth.ts` |
| Tokens held **in memory only**, not in localStorage/sessionStorage; silent renew | ✅ |
| Auth code removed from the URL and history after the callback | ✅ |
| `credentials: 'omit'` and same-origin fetch; no cookies, so no CSRF surface | ✅ `frontend/src/api.ts` |
| React output escaping; no `dangerouslySetInnerHTML` | ✅ |
| CSV export guarded against **formula injection** (CWE-1236) | ✅ `frontend/src/format.ts` |
| Strict CSP, HSTS, frame-ancestors, etc. served with the SPA | ✅ `frontend/deploy/nginx.conf.template` |
| No source maps in production builds | ✅ `vite.config.ts` |
| Subresource Integrity / dependency pinning via lockfile, `npm audit` in CI | ✅ CI |

### 4.2 Edge & network
| Control | Status |
|---|---|
| TLS 1.2+ only, HSTS preload, managed certificates | 📋 |
| WAF (OWASP Core Rule Set), bot management, geo / IP rules | 📋 |
| DDoS protection (cloud-native) | 📋 |
| Gateway rate limits per IP **and** per token subject/tenant | 📋 (in-app backstop ✅) |
| API and DB in **private subnets**; DB not reachable from the internet | 📋 |
| Service-to-service mTLS (service mesh or gateway) | 📋 |
| Egress allow-list: the API only needs the IdP (JWKS) and the DB | 📋 |

### 4.3 API (application)
| Control | Status |
|---|---|
| **Authentication on every endpoint** except `/api/health`; JWT signature, `iss`, `aud`, `exp`, `iat`, `sub` required | ✅ `app/security.py` |
| Algorithm allow-list (RS/ES/PS only); `alg=none` and HS256 key confusion rejected | ✅ tested |
| **RBAC** per endpoint via `require_role(...)`, with roles from the token | ✅ tested |
| Auth **cannot be disabled outside `APP_ENV=development`**; startup fails without `OIDC_ISSUER` | ✅ tested |
| Strict Pydantic validation: types, ranges, enum interval lengths, max 20,000 intervals | ✅ |
| Upload hardening: `.csv` only, streamed size cap, strict UTF-8, row-level parse errors | ✅ tested |
| Request body size limit, trusted-host check, CORS allow-list (no credentials) | ✅ tested |
| Per-client rate limiting (in-process backstop) | ✅ tested |
| Security headers: CSP `default-src 'none'`, nosniff, DENY framing, no-referrer, COOP/CORP, `Cache-Control: no-store`, HSTS | ✅ tested |
| OpenAPI and `/docs` **disabled in production** | ✅ tested |
| Generic 500s (no stack traces); validation errors don't echo input | ✅ tested |
| Request ID on every response; structured audit log line per request (who, what, status) | ✅ |
| Container: non-root user, read-only root FS, dropped capabilities, minimal base image | ✅ `backend/Dockerfile` (runtime flags 📋) |

### 4.4 Database
| Control | Status |
|---|---|
| **Row-Level Security ENABLED and FORCED on every table**, so even the table owner is subject to it | ✅ `db/migrations/001_init.sql` |
| **RESTRICTIVE tenant-isolation policy** that no other policy can widen | ✅ tested |
| **Per-command policies**: SELECT = viewer, INSERT/UPDATE = planner, DELETE = admin or creator-planner | ✅ tested |
| `created_by` must equal the caller on INSERT (no impersonation) | ✅ tested |
| Ownership columns (`tenant_id`, `group_id`, `created_by`, …) **immutable** by trigger | ✅ tested |
| Composite foreign keys stop child rows pointing across groups or tenants | ✅ |
| **Fails closed**: no request context → zero rows visible on every table | ✅ tested |
| Separate roles: `capacity_owner` (migrations, NOLOGIN) and `capacity_app` (runtime: no BYPASSRLS, not owner, least-privilege grants) | ✅ tested |
| **Append-only audit log** written by a SECURITY DEFINER trigger; the app has no INSERT/UPDATE/DELETE on it | ✅ tested |
| `SECURITY DEFINER` functions pin `search_path`; `PUBLIC` privileges revoked | ✅ |
| Encryption at rest (KMS / CMK), TLS `sslmode=verify-full` in transit | 📋 |
| IAM / Entra database authentication (no static DB passwords) | 📋 |
| Automated encrypted backups, PITR, restore drills | 📋 |
| `pgaudit` for DDL and role changes → SIEM | 📋 |

### 4.5 Secrets, identity & access
| Control | Status |
|---|---|
| No secrets in code or images; config via environment, values from the secrets manager | ✅ (by design) / 📋 (platform) |
| `.env*` files git-ignored; secret scanning (gitleaks) in CI | ✅ |
| IdP enforces MFA, Conditional Access and short access-token lifetimes (≤ 60 min) | 📋 |
| Role assignment through IdP groups and access reviews (joiner/mover/leaver) | 📋 |
| Workload identity for the API (managed identity / IRSA), with no long-lived cloud keys | 📋 |

### 4.6 Supply chain & CI/CD
| Control | Status |
|---|---|
| Tests (unit, API security, RLS against real Postgres) on every PR | ✅ `.github/workflows/ci.yml` |
| SAST (Bandit), dependency audit (`pip-audit`, `npm audit`), secret scan (gitleaks) | ✅ CI |
| Container image scan (Trivy), fails on HIGH/CRITICAL | ✅ CI |
| Least-privilege workflow token (`permissions: contents: read`) | ✅ |
| Branch protection, required reviews, signed commits | 📋 (GitHub settings) |
| Image signing (cosign) + admission policy that allows only signed images | 📋 |
| Dependabot / Renovate for dependency updates | 📋 |

### 4.7 Monitoring, detection & response
| Control | Status |
|---|---|
| Structured audit log per request (request ID, subject, path, status, latency) | ✅ |
| Database audit trail for every data change (old/new values, user, DB role) | ✅ |
| Ship logs to SIEM; alert on 401/403 spikes, 429 bursts, RLS violations (`42501`) | 📋 |
| Incident runbook; key / token revocation procedure | 📋 |

## 5. Row-Level Security model (detail)

```
app.tenants ──< app.planning_groups ──< app.memberships >── app.users
                       │
                       ├──< app.forecasts ──< app.forecast_intervals
                       └──< app.plans
app.audit_log   (append-only, written by trigger)
```

* **Context.** At the start of each transaction the API calls
  `app.begin_request(issuer, subject)`. This runs only **after** the API has verified the JWT.
  It maps the IdP identity to an *active* user and sets `app.user_id` / `app.tenant_id` as
  **transaction-local** settings, so pooled connections can't leak context between requests.
* **Two policy layers** on every business table:
  1. `tenant_isolation`: `AS RESTRICTIVE`, `tenant_id = app.current_tenant_id()`
  2. command-specific permissive policies using `app.has_group_role(group_id, min_role)`
* **Fails closed.** If the context is missing, the helper functions return `NULL` and every
  policy evaluates to false.
* **Known residual risk.** `app.user_id` is a session setting. Code that can run arbitrary SQL
  as `capacity_app` (for example through SQL injection) could set it to another *real* user in
  the same database. Mitigations: parameterised queries only (no string-built SQL), Bandit in CI,
  code review, DB audit. A further hardening option is a context token signed with an
  HMAC key held only by a `SECURITY DEFINER` function.

## 6. Threat model (STRIDE summary)

| Threat | Example | Primary controls |
|---|---|---|
| **S**poofing | Forged or expired token, `alg=none`, key confusion | JWKS signature check, alg allow-list, iss/aud/exp, MFA at IdP |
| **T**ampering | Move a plan to another group; edit audit rows | RLS WITH CHECK, immutable-column trigger, append-only audit, no grants |
| **R**epudiation | "I didn't delete that plan" | DB audit trigger (user + db role + old/new), request audit log with request ID |
| **I**nformation disclosure | Cross-tenant read, stack traces, verbose errors | RESTRICTIVE tenant RLS, group RLS, generic errors, docs off in prod, no-store |
| **D**enial of service | Huge upload, million-interval plan, request floods | Body/upload caps, 20k-interval limit, MAX_AGENTS bound, rate limits, WAF |
| **E**levation of privilege | Viewer calls a planner endpoint; app role disables RLS | API RBAC + DB RBAC, FORCE RLS, app role not owner/no BYPASSRLS |

## 7. Environments & configuration

| Variable | Purpose | Default |
|---|---|---|
| `APP_ENV` | `development` or `production` | `production` |
| `AUTH_DISABLED` | Local-only bypass; **refused unless `APP_ENV=development`** | `false` |
| `OIDC_ISSUER` / `OIDC_AUDIENCE` / `OIDC_JWKS_URL` | Token validation | required |
| `OIDC_ROLES_CLAIM` | Claim holding role names | `roles` |
| `CORS_ORIGINS` | Comma-separated allow-list | none (same-origin) |
| `ALLOWED_HOSTS` | Trusted `Host` headers | `localhost` |
| `MAX_UPLOAD_BYTES` / `MAX_BODY_BYTES` | Size caps | 2 MB / 5 MB |
| `RATE_LIMIT_PER_MINUTE` | Per-client backstop | 120 |

Use separate dev, test and prod environments, each with its own IdP app registration, database and
secrets. Production data is never copied to lower environments unmasked.

## 8. Roadmap

1. **Persistence API.** Add `GET/POST/PUT/DELETE /api/groups/{id}/forecasts|plans` on top of the
   RLS schema, using a `db.session()` helper that always calls `app.begin_request` first.
2. **Admin API.** Manage memberships, tenant-admin role, and access reviews export.
3. **Planning features.** Multi-skill / channel (chat, email, back-office with deferred SLAs),
   forecast models (seasonality, trend), what-if scenarios, attrition and hiring plan.
4. **Platform.** Infrastructure as code (Terraform/Bicep) for the controls marked 📋 above.

## 9. Open decisions

| Decision | Options | Recommendation |
|---|---|---|
| Cloud | Azure · AWS · GCP · on-prem | Whatever your organisation already runs; the design is portable |
| Identity provider | Entra ID · Okta · Keycloak · Auth0 | Your existing corporate IdP, for MFA and joiner/mover/leaver processes |
| Tenancy | Single organisation vs. multi-tenant SaaS | Schema supports both; keep RLS either way |
| Data residency / compliance | GDPR, SOC 2, ISO 27001 | Decide before the first production deploy |
