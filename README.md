# Capacity Plan

Contact-centre workforce capacity planning. Load an interval forecast (calls and AHT), and the app
works out agents per interval with **Erlang C**, applies an occupancy cap and shrinkage, and rolls
up to daily hours, **weekly required FTE** and the gap against current headcount.

Built security-first: OIDC/JWT auth and RBAC on every endpoint, hardened HTTP, and PostgreSQL
**Row-Level Security** enforcing tenant and group isolation in the database itself.
See **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** for the architecture, layer-by-layer
security controls, the RLS model and the threat model.

```
backend/    FastAPI API: Erlang C engine, planning, auth/RBAC, hardening
frontend/   React + TypeScript SPA (Vite), OIDC PKCE login
db/         PostgreSQL migrations with RLS policies, roles and audit trail
docs/       Architecture & security design
samples/    Example forecast CSV
```

## Run locally

Requires Python 3.12+ and Node 20+. Authentication is disabled **for local development only**.
The API refuses to start with auth disabled unless `APP_ENV=development`.

**API** (http://localhost:8000, docs at `/docs` in development only):

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
APP_ENV=development AUTH_DISABLED=true .venv/bin/uvicorn app.main:create_app --factory --reload
```

**Web app** (http://localhost:5173, proxies `/api` to the API):

```bash
cd frontend
cp .env.example .env.development.local
npm install
npm run dev
```

## Tests

```bash
cd backend && .venv/bin/pytest -q
```

This runs the Erlang C maths (checked against the closed-form formula), the planning roll-ups,
CSV parsing, API security (bad and forged tokens, RBAC, headers, size and rate limits, CORS),
and the **database RLS suite**. The RLS suite starts a throwaway PostgreSQL if one is installed,
or uses `RLS_TEST_ADMIN_DSN`; otherwise it is skipped.

## Forecast CSV format

```csv
start,calls,aht
2026-01-05 08:00,42,290
2026-01-05 08:30,61,295
```

`start` may instead be separate `date` + `time` columns. `aht` (seconds) is optional and falls
back to the default AHT. Header synonyms such as `volume`, `offered` and `interval` are accepted.
Max 2 MB, UTF-8.

## Production configuration

Set `OIDC_ISSUER`, `OIDC_AUDIENCE` (and optionally `OIDC_JWKS_URL`, `OIDC_ROLES_CLAIM`),
`ALLOWED_HOSTS` and `CORS_ORIGINS` on the API, and `VITE_OIDC_AUTHORITY` / `VITE_OIDC_CLIENT_ID`
at frontend build time. Tokens need a `roles` claim containing `capacity.viewer`,
`capacity.planner` or `capacity.admin`. See `docs/ARCHITECTURE.md` §7.
