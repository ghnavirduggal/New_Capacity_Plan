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
* **Automatic data feeds** (API keys for push, scheduled HTTPS pulls), **data-quality checks** on every
  load, and **e-mail / Microsoft Teams notifications** with digests (see *Feeds & notifications*).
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

Requires Python 3.12+, Node 24 LTS (the web image and CI use it; 22.6+ still runs the web unit tests,
which use `--experimental-strip-types`) and PostgreSQL 16. Sign-in is disabled **for local development
only**: the API refuses to start that way unless `APP_ENV=development`.

**1. Database** (one-off, with an admin connection):

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements-dev.txt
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

**Trying approvals locally.** With sign-in disabled every request is the same person,
"Local Developer", and whoever submits a plan cannot approve it (separation of duties), so
**Approve never appears** for a plan you submitted. To act as a second admin, start a second
API with a different `DEV_USER` (honoured only with `AUTH_DISABLED=true`, which itself is refused
outside `APP_ENV=development`) and point a second web app at it:

```bash
cd backend
APP_ENV=development AUTH_DISABLED=true DEV_USER=second-admin TENANT_KEY=default DATABASE_URL="host=localhost dbname=capacity user=capacity_app password=devonly" .venv/bin/uvicorn app.main:create_app --factory --port 8001
cd ../frontend && npm run build && BACKEND_URL=http://127.0.0.1:8001 npx next start -H 127.0.0.1 -p 3001
```

The second web app runs from the production build: a second dev server in the same folder
refuses to start while the first is running. `BACKEND_URL` is read on each request, so one
build serves both. Submit on http://localhost:3000, approve on http://localhost:3001. The test suite exercises the
same flow with separate identities (`tests/test_api_db.py::test_approval_requires_admin_and_separation_of_duties`).

**Seeing the app as a viewer or recruiter locally.** Add `DEV_ROLES` to the same command
(development only, with `AUTH_DISABLED=true`; refused anywhere else), e.g.
`DEV_ROLES=capacity.viewer@Retail` or `DEV_ROLES=capacity.recruiter@Retail,capacity.viewer@Cards`.
The dev identity then has exactly those roles, so plans outside them are read-only and New plan is off.

**Upgrading.** After pulling a new version, re-run the database step (without `--app-password`, so the
`capacity_app` password is left as it is) before starting the API: `init_db` applies any new migrations
and skips the ones already applied, so it is safe to run on every upgrade.

```bash
cd backend
.venv/bin/pip install --require-hashes --no-deps -r requirements-dev.txt
.venv/bin/python -m scripts.init_db --admin-dsn "host=localhost user=postgres dbname=postgres" --db capacity --tenant-key default
```

Docker Compose does this for you: its `migrate` service runs `init_db` on every `docker compose up`.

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
* end-to-end API-plus-database flows;
* **rules checked on generated plans** (`tests/test_properties.py`, Hypothesis): week, month and
  day views add up the same, a roll-up is the sum of its plans, a month edit reads back as typed,
  supply does not depend on the plan's start date, and accepted Settings never give a negative or
  infinite requirement. CI runs a fixed set of examples; `HYPOTHESIS_PROFILE=deep` searches more;
* **shared-rule guards** (`tests/test_guards.py`): scope names, plan-of-record totals and settings
  ranges go through their one implementation (ARCHITECTURE "Shared rules");
* **feature specs** (`tests/test_specs.py`): every spec in `docs/specs` has the template's sections,
  and a built spec has its review filled in. New pages, endpoints and calculations start with a
  spec: see [`docs/specs/README.md`](docs/specs/README.md);
* **API fuzzing** (`tests/test_api_fuzz.py`): every endpoint in the OpenAPI description gets
  malformed bodies (wrong types for the fields its code reads, one level down too), junk path and
  query values, as an admin and as a viewer, and must answer 4xx, never 5xx. New endpoints are
  covered automatically.

The database tests start a throwaway PostgreSQL if one is installed, or use `RLS_TEST_ADMIN_DSN`.
The web proxy's guards (client address, body cap) have Node unit tests: `cd frontend && npm test`.
**Accessibility:** `cd frontend && BASE_URL=http://localhost:3000 node scripts/a11y.mjs` runs axe-core
(WCAG 2.1 A/AA) on the main pages and a plan page, light and dark, desktop and phone, against a
running app; CI's `a11y` job builds the app, seeds a demo plan (`backend/scripts/seed_demo.py`) and
fails on any violation.
**A planner's journey in a browser:** `cd frontend && node scripts/e2e.mjs` (`BASE_URL`, `API_URL` as
above) uploads, plans, compares and exports through the pages, and checks the figures against the worked
example of spec 0006. Only for a local app with sign-in disabled. The same CI job runs it.
The type check is `cd frontend && npx tsc --noEmit -p .`. There is no linter yet (Next.js 16 dropped
`next lint`); adding ESLint with a flat config is a planned task.

## Dependencies

Python packages are installed from **hash-locked** files: `backend/requirements.txt` (runtime, used by
the Docker image) and `backend/requirements-dev.txt` (tests and CI tools) are compiled from
`requirements.in` / `requirements-dev.in` with every version pinned and every file's SHA-256 listed, and
are installed with `pip install --require-hashes`. To change a dependency, edit the `.in` file and
regenerate both locks (needs network access to PyPI):

```bash
cd backend
pip install pip-tools
pip-compile --allow-unsafe --generate-hashes --strip-extras -o requirements.txt requirements.in
pip-compile --allow-unsafe --generate-hashes --strip-extras -o requirements-dev.txt requirements-dev.in
```

Docker base images and CI images are pinned by digest and GitHub Actions by commit SHA;
`.github/dependabot.yml` proposes updates for pip, npm, Docker, docker-compose and Actions weekly. The
images named in `ci.yml` itself (the PostgreSQL service, gitleaks, Trivy) are bumped by hand.

## FTE demand file format

| Column | Notes |
|---|---|
| `date` / `week` / `month` | Date of the day, the week's Monday, or the month's first day |
| `interval` | Optional `HH:MM`. Voice and Chat only, never Back Office |
| `productive_fte` | FTE on task, before shrinkage |
| `total_fte` | FTE including shrinkage |
| `shrinkage_pct` | Optional. Falls back to the page's default |

Templates for each grain can be downloaded in **Settings › Data uploads** (FTE demand).

## Feeds & notifications

Everything here is **off until configured**: no feed runs and no message is sent until a tenant admin
creates a feed or key and a person turns notifications on (Admin › Feeds & API keys, Settings › My
notifications). Calculated numbers do not change.

* **Worker.** Scheduled pulls, message delivery, daily digests and alert notifications run in a separate
  process: `python -m app.worker` (or `--once` from an external scheduler). In Docker it is the `worker`
  service. It uses the same `DATABASE_URL` (as `capacity_app`) as the API. Several workers may run at once.
* **Push API.** `POST /api/feeds/push/<kind>` with header `X-API-Key: cck_…` (or `Authorization: Bearer cck_…`); both pass through the web front door. Kinds: `volume_forecast`,
  `volume_actual`, `volume_tactical`, `fte_demand`, `budget`, `attrition`, `shrinkage`, `headcount`,
  `roster`, `new_hire`, `hiring_results`. Body: `{"scope": {"business_area", "sub_business_area",
  "channel", "site"}, "rows": [...], "mode": "replace"|"append", "mapping": {"Source col": "field"}}`, or a
  raw CSV/JSON/XLSX body with `?format=csv&business_area=…&sub_business_area=…&channel=…`.
  `200` = loaded (`status` ok or warning), `422` = rejected by validation or data-quality checks (row-level
  reasons in `errors`), `401` bad/revoked key, `403` outside the key's kinds or business areas.
* **Pull feeds** fetch over **HTTPS only** (no SFTP: no SFTP library is available in this build), with
  redirects refused and private/loopback addresses blocked.

| Variable | Used by | Purpose |
|---|---|---|
| `CAPACITY_SECRETS_KEY` | API + worker | 32 random bytes, base64 (`python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`). Encrypts feed credentials, feed URL query strings (e.g. SAS tokens) and Teams webhook URLs (AES-256-GCM). Required for those features; keep it in your secrets manager |
| `CAPACITY_SECRETS_KEY_OLD` | API + worker | previous key during rotation (decrypt only). To rotate: set the new key as `CAPACITY_SECRETS_KEY` and the old one here, restart, run `python -m scripts.rotate_secrets --admin-dsn "<superuser DSN with dbname=capacity>"` with the same two variables (moves every feed credential, feed URL query and Teams webhook to the new key; `--dry-run` only counts), and once it reports `0 still on an old key` remove this variable and restart |
| `APP_BASE_URL` | API + worker | e.g. `https://capacity.example.com`, for links in messages |
| `SMTP_HOST`, `SMTP_PORT` (587), `SMTP_FROM` | worker | e-mail relay; e-mail is skipped while these are unset |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | worker | optional relay login (needs `SMTP_TLS=starttls` or `ssl` outside development) |
| `SMTP_TIMEOUT` (15) | worker | seconds to wait for the mail server |
| `SMTP_TLS` | worker | `starttls` (default), `ssl`, or `none` (an unauthenticated local relay only: with credentials it is refused at start-up outside development) |
| `TEAMS_ALLOWED_HOSTS` | API + worker | host suffixes a Teams webhook may use (default `webhook.office.com, logic.azure.com, api.powerplatform.com, environment.api.powerplatform.com`) |
| `WORKER_POLL_SECONDS` (30), `NOTIFY_ALERTS_EVERY_MINUTES` (360) | worker | how often to look for work / re-check alerts |
| `NOTIFY_MAX_IDLE_DAYS` (30) | API + worker | no e-mail / Teams messages to people who have not signed in for this many days (their roles are those of their last sign-in); tenant admins can also deactivate a person in Admin › People & access |
| `FEEDS_MAX_BYTES` (20 MB), `FEEDS_TIMEOUT_SECONDS` (30, one read), `FEEDS_TOTAL_SECONDS` (120, a whole fetch) | API + worker | limits for fetched files and Teams webhooks |
| `FEEDS_WORKERS` (2) | worker | feed pulls run at once (at most one per tenant); "Run now" is run by the worker |
| `FEEDS_ALLOW_HTTP`, `FEEDS_ALLOW_PRIVATE_HOSTS` | API + worker | local testing only; refused unless `APP_ENV=development` |

The worker also deletes old records once an hour: messages after 90 days, feed and API-key run history and
data-quality results after 12 months (the newest result of each dataset stays).

Data-quality thresholds are ordinary Settings (Settings › Data-quality checks), not environment variables.

## Production configuration

* **API:** set `OIDC_ISSUER`, `OIDC_AUDIENCE`, `DATABASE_URL` (as `capacity_app`, TLS),
  `ALLOWED_HOSTS`, and either `TENANT_KEY` or `OIDC_TENANT_CLAIM`. **`OIDC_AUDIENCE` is required**: the
  API refuses to start without it, and every token must carry it in `aud` (tokens the identity provider
  issued for other applications are refused). Use the API's application ID URI / client id.
  Set `OIDC_JWKS_URL` when the provider does not serve its signing keys at
  `<issuer>/.well-known/jwks.json` (Microsoft Entra: `https://login.microsoftonline.com/<tenant-id>/discovery/v2.0/keys`).
* **Web:** build with `NEXT_PUBLIC_OIDC_AUTHORITY` and `NEXT_PUBLIC_OIDC_CLIENT_ID`, and set
  `BACKEND_URL`, `TRUSTED_PROXY_HOPS` and `MAX_BODY_BYTES` at runtime (below).
* **Tokens** carry roles in the `roles` claim: `capacity.viewer`, `capacity.planner`, `capacity.recruiter` or
  `capacity.admin`. Each can be scoped to one business area, e.g. `capacity.planner@Retail`.

| Variable | Used by | Default | Purpose |
|---|---|---|---|
| `OIDC_AUDIENCE` | API | none (required) | expected `aud` of access tokens |
| `MAX_BODY_BYTES` | API + web | 25 MB | largest request body, counted as it arrives (chunked bodies included); 413 beyond it. Set the same value on both. Only data uploads (including API-key pushes) take this much; every other API route takes at most 2 MB (a JSON 413 beyond it). A JSON body is also refused (413) when it would parse into more than 5 million values, and at most 3 bodies over 1 MB are parsed at once (one per user; 503 with Retry-After beyond). JSON nested more than 64 levels is refused (422), and table cells must be text or numbers. Worst case one 25 MB body costs about 600 MB while it is parsed (a roster preview returns at most 200 rows, and a roster save is refused above 500,000 person-day rows), so keep the api container at 2 GB or more (`mem_limit` in docker-compose) |
| `MAX_UPLOAD_BYTES` | API | 10 MB | largest uploaded file (multipart uploads are cut off at this size plus 64 KB before they are spooled) |
| `RATE_LIMIT_PER_MINUTE` | API | 600 | requests per client address per minute that are not signed in (no or invalid token, a token with no role in this application, a failed API key; with sign-in disabled, all requests). Signed-in users meet their own limit first, before the body is read, so everyone behind one load balancer or NAT address is not limited together. Rate limit at the gateway too |
| `RATE_LIMIT_SIGNED_IN_PER_ADDRESS_PER_MINUTE` | API | 10 × `RATE_LIMIT_PER_MINUTE` | ceiling on signed-in requests per organisation and client address, counted only after each user's own limit admitted them (one user flooding cannot use it up). 0 = off |
| `RATE_LIMIT_PER_USER_PER_MINUTE` | API | 600 | requests per signed-in user / API key per minute, whatever address they use |
| `NOTIFICATION_TESTS_PER_MINUTE` | API | 1 | "Send a test message" per user per minute (429 beyond); 0 = off |
| `INFLIGHT_PER_USER`, `INFLIGHT_PER_TENANT` | API | 4, `DB_POOL_MAX` ÷ 2 | requests one signed-in user, and one tenant, may have in progress at once (429 beyond, checked before the request takes a thread or connection). The tenant cap is never above half the database pool, and the user cap never above the tenant cap; 0 = off. The browser keeps each tab to 3 at once and retries a short busy refusal |
| `DB_QUERY_SECONDS` | API + worker | 30 | longest one database statement may run, waiting for another person's save included (0 to 3600; 0 = no limit). Beyond it the statement is stopped, nothing of that request is saved and the answer is a 504. The worker's hourly clean-up may take 10 minutes; `init_db` has no limit |
| `HEAVY_READ_CONCURRENCY` | API | 2 | whole-file reads (shift schedule, headcount) decoded at once, shared fairly across tenants |
| `TRUSTED_PROXY_HOPS` | web | 1 | reverse proxies in front of the web server that append to `X-Forwarded-For` (see "Client address") |
| `FORWARDED_ALLOW_IPS` | API (uvicorn) | 127.0.0.1 | address(es) of the web tier, the only source whose `X-Forwarded-For` is trusted |

**Client address.** The browser only talks to the web server, whose `/api` proxy forwards one
`X-Forwarded-For` entry to the API: the one the outermost *trusted* proxy appended, counted
`TRUSTED_PROXY_HOPS` from the right (entries further left were typed by the client and are ignored).
`1` (default) is right for a deployment with one TLS proxy / load balancer in front that appends the
client address (nginx `$proxy_add_x_forwarded_for`, Azure Front Door / Application Gateway, AWS ALB);
use `2` for e.g. CDN + load balancer. It is **not** safe when clients can reach the web server directly:
a client that sends its own `X-Forwarded-For` header then chooses the right-most entry, i.e. the address
the per-address limit and the audit log see (the per-user / API-key limit still applies). The shipped
`docker-compose.yml` therefore puts a small Caddy proxy (`proxy` service, `deploy/Caddyfile`) in front
and does not publish the web container: Caddy ignores a client's `X-Forwarded-For` and sets the real
client address, so `1` is correct there too. For a pilot with a domain name, use the pilot override
below (never publish the local stack). In production, run behind at least one proxy that appends the
client address, and do not let clients reach the web server around it.

### Pilot deployment

`docker-compose.yml` on its own is the **local** stack: sign-in is disabled (every visitor is a tenant
admin), its passwords are fixed, and it answers on 127.0.0.1 only because that is the only address it
listens on: the `127.0.0.1:` port bindings in `docker-compose.yml` (and `npm run dev`, which listens on
127.0.0.1) are the security boundary, so never change them to publish the local stack. Its web server
also refuses requests whose Host header is not `localhost`; that stops a web page in your browser from
reaching it (DNS rebinding), but anyone who can connect can send any Host header, so it is not a
network control. The API refuses to start with `AUTH_DISABLED=true` next to an `OIDC_ISSUER`, so it
cannot be half-configured. For a pilot on a host name, add the override:

```bash
cp deploy/pilot.env.example .env   # fill in every value; never commit .env
docker compose -f docker-compose.yml -f docker-compose.pilot.yml up -d --build
```

The override (Docker Compose 2.24+) sets `APP_ENV=production` with sign-in on (`OIDC_ISSUER`,
`OIDC_AUDIENCE`, `OIDC_CLIENT_ID`), builds the web app with sign-in, uses your database passwords,
and publishes Caddy on ports 80/443 with `deploy/Caddyfile.pilot`, which obtains and renews a TLS
certificate for `CAP_HOST` (kept in the `caddy_data` volume). Compose refuses to start until every
required value is set. Two more depend on your identity provider: `OIDC_JWKS_URL` (where it publishes
its signing keys; needed for Microsoft Entra) and `OIDC_SCOPE` (include the API's own scope, so the
access token is issued for `OIDC_AUDIENCE`). `CAP_HOST` must resolve to the machine and ports 80/443
must be reachable for the certificate. Start a pilot on a fresh database volume (`docker compose down -v`): an existing
local volume keeps the local passwords.

### Front door without Caddy (nginx)

Where Caddy is not allowed, nginx can be the front door instead. It uses the official unprivileged
image (`nginx/nginx-unprivileged`, stable, pinned by digest; the older `nginxinc/` namespace is
archived) and makes the same guarantees, which `tests/test_pilot_config.py` checks:

* it **replaces** any `X-Forwarded-For` sent by the client with the address that really connected,
  so `TRUSTED_PROXY_HOPS=1` stays correct;
* it refuses bodies over 25 MB (`MAX_BODY_BYTES`) and streams uploads and downloads instead of
  buffering them in memory;
* API calls get JSON errors even when nginx answers itself (too large, web server restarting or
  too slow), so the app shows a plain message;
* it runs as a non-root user with a read-only file system and no capabilities.

All three third-party images (PostgreSQL, Caddy, nginx) are built from `deploy/images`: the upstream image, pinned by digest, with its packages patched (see `deploy/images/README.md`). CI scans them with Trivy, like the app images, on every change and weekly; Dependabot keeps each pinned base current. Building needs the Alpine package repositories, as the app images do; with a mirror, set `POSTGRES_IMAGE` / `NGINX_IMAGE` (and `CADDY_IMAGE` / `GOLANG_IMAGE` for Caddy) in `.env`.

Local stack:

```bash
docker compose -f docker-compose.yml -f docker-compose.nginx.yml up -d --build
```

Pilot: nginx does not obtain certificates. Use one from your organisation's CA for `CAP_HOST`,
with the full chain (your certificate, then the intermediates). It goes into a Docker volume,
owned by the user nginx runs as (101) and readable only by it; this works the same on Linux and
Docker Desktop, and uses only the nginx image you already pull:

```bash
cp deploy/pilot.env.example .env                  # fill in every value
docker volume create cap_certs
docker run --rm --user 0 -v cap_certs:/certs -v "$PWD/fullchain.pem:/src/tls.crt:ro" \
  -v "$PWD/private.key:/src/tls.key:ro" "${NGINX_IMAGE:-nginx/nginx-unprivileged:1.30.9-alpine}" \
  sh -c 'install -m 444 /src/tls.crt /certs/tls.crt && install -o 101 -g 101 -m 400 /src/tls.key /certs/tls.key'
docker compose -f docker-compose.yml -f docker-compose.pilot.yml -f docker-compose.pilot-nginx.yml up -d --build
```

Port 80 only redirects to `https://CAP_HOST`. On 443, a TLS handshake for any other host name is
refused. Replace the certificate before it expires (run the same `docker run` again), then restart
the proxy:

```bash
docker compose -f docker-compose.yml -f docker-compose.pilot.yml -f docker-compose.pilot-nginx.yml restart proxy
```

**A load balancer in front of the front door** (nginx or Caddy): set `TRUSTED_LB_CIDR` in `.env`
to the balancer's address range (one CIDR). The front door then takes each user's address from
the balancer's `X-Forwarded-For` and still passes exactly one, real address on, so leave
`TRUSTED_PROXY_HOPS` at 1. Without it every user appears as the balancer's address.

If Docker Hub is blocked, set `NGINX_IMAGE` in `.env` to your registry's mirror of the same image.
If your organisation already runs a load balancer or reverse proxy (F5, Azure Application Gateway,
AWS ALB, IIS with ARR), you can use that instead. It must set or append the client address to
`X-Forwarded-For`, and clients must not be able to reach the web container around it.

**Uploads** are read in a worker thread with caps of 1,000 columns and 2,000,000 cells per file (413
with a plain reason beyond that). Files over 1 MB are spooled to the API's temporary directory (`TMPDIR`,
`/tmp`); in Docker give it a size limit (the compose file uses a 128 MB tmpfs).
