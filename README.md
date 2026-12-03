# CAP-CONNECT — Capacity Planning

Contact-centre capacity planning: the forecasting team shares demand, planners manage supply
(roster, hiring classes, training and nesting, attrition, shrinkage, overtime, seats, budgets)
and see requirement against supply at interval, day, week or month.

* UI ported from CAP-CONNECT (Next.js), without the Forecasting workspace.
* Plan types: Volume Based, Billable Hours Based, FTE Based, FTE Based Billable Transaction, and
  **FTE Demand Based**. FTE Demand Based takes productive and/or total FTE from the forecasting
  team at any grain and derives the missing one from shrinkage.
* **Capacity Roll-up** by business hierarchy (Business Area › Sub Business Area › LOB › Site) and by
  location, with net over/under and gross hiring need; charts of required vs supply on plans,
  roll-ups and Settings › Data uploads; light/dark theme; WCAG 2.1 AA checked.
* **Operational Dashboard hub** (one filter bar, click-to-filter charts, Capacity · Hiring · Attrition &
  Shrinkage · Budget vs Actual · Data freshness tabs, saved views, chart export, alerts) and a **Hiring
  Cadence** page where HR (`capacity.recruiter`) records hiring results that flow back into plan supply.
* Security at every layer: OIDC sign-in with PKCE, per-request CSP, API role gates, and
  PostgreSQL **row-level security** by tenant and business area, with an append-only audit trail.

See **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** for the architecture, security controls,
data model, calculation method and threat model.

```
frontend/   Next.js app (pages, components, OIDC auth, API client)
backend/    FastAPI API: routers, calculation engine (app/calc), RLS-scoped DB access
db/         PostgreSQL migrations: roles, schema, RLS policies, triggers
docs/       Architecture & security design
samples/    Example files
```

## Run locally

Requires Python 3.12+, Node 20+ and PostgreSQL 15+. Sign-in is disabled **for local development
only**: the API refuses to start that way unless `APP_ENV=development`.

**1. Database** (one-off, with an admin connection):

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m scripts.init_db --admin-dsn "host=localhost user=postgres dbname=postgres" --db capacity --tenant-key default --app-password devonly
```

**2. API** (http://localhost:8000):

```bash
cd backend
APP_ENV=development AUTH_DISABLED=true TENANT_KEY=default DATABASE_URL="host=localhost dbname=capacity user=capacity_app password=devonly" .venv/bin/uvicorn app.main:create_app --factory --reload
```

**3. Web app** (http://localhost:3000):

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Or run the whole stack with Docker (local only, sign-in disabled):

```bash
docker compose up --build
```

## Tests

```bash
cd backend && .venv/bin/pytest -q
```

The suite covers:
* the calculation engine, with hand-checked numbers for every plan type and grain;
* API security: tokens, roles, headers and limits;
* database RLS, connecting as the real runtime role;
* end-to-end API-plus-database flows.

The database tests start a throwaway PostgreSQL if one is installed, or use `RLS_TEST_ADMIN_DSN`.

## FTE demand file format

| Column | Notes |
|---|---|
| `date` / `week` / `month` | Date of the day, the week's Monday, or the month's first day |
| `interval` | Optional `HH:MM`. Voice and Chat only, never Back Office |
| `productive_fte` | FTE on task, before shrinkage |
| `total_fte` | FTE including shrinkage |
| `shrinkage_pct` | Optional. Falls back to the page's default |

Templates for each grain can be downloaded from the **FTE Demand** page.

## Production configuration

* **API:** set `OIDC_ISSUER`, `OIDC_AUDIENCE`, `DATABASE_URL` (as `capacity_app`, TLS),
  `ALLOWED_HOSTS`, and either `TENANT_KEY` or `OIDC_TENANT_CLAIM`.
* **Web:** build with `NEXT_PUBLIC_OIDC_AUTHORITY` and `NEXT_PUBLIC_OIDC_CLIENT_ID`, and set
  `BACKEND_URL` at runtime.
* **Tokens** carry roles in the `roles` claim: `capacity.viewer`, `capacity.planner` or
  `capacity.admin`. Each can be scoped to one business area, e.g. `capacity.planner@Retail`.
