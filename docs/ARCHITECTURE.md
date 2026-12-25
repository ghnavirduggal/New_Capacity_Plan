# CAP-CONNECT: Architecture & Security Design

> **Status legend:** ✅ implemented in this repo and tested · 🟡 partially implemented · 📋 planned (platform / deployment work)

## 1. What the system does

CAP-CONNECT is a contact-centre **capacity planning** application. Demand comes from the
forecasting team (FTE demand) or from volume/AHT uploads; planners manage **supply** to meet it:
roster, hiring classes, training and nesting, attrition, shrinkage, overtime, seats, budgets.

Plan types:

| Plan type | Demand input | Requirement |
|---|---|---|
| Volume Based | Volume + AHT/SUT uploads (interval, day, week or month) | Voice/chat: Erlang C per interval (SL target, occupancy cap), or Erlang A with customer patience and an optional abandon ceiling (Settings); back office: linear, TAT-window or Erlang model (Settings) plus a day-by-day backlog projection against supply; outbound: dials × connect rate, linear or Erlang dialler model; ÷ (1 − shrinkage) |
| Billable Hours Based | Billable hours per week (grid or upload) | hours ÷ FT weekly hours, ÷ (1 − shrinkage) |
| FTE Based | Billable FTE per week | FTE ÷ (1 − shrinkage) |
| FTE Based Billable Transaction | Transactions × SUT ÷ efficiency | as above |
| **FTE Demand Based** (new) | **Productive and/or total FTE shared by the forecasting team**, interval (voice/chat), day, week or month | given; the missing one derived: total = productive ÷ (1 − shrinkage) |

Pages (Forecasting workspace intentionally excluded): Home, Planning Workspace, Plan Detail,
BA roll-up, Operational Dashboard (hub; tabs Capacity, Hiring, Attrition & Shrinkage, Budget vs Actual, Cost, Data freshness), Hiring Cadence, Employee Roster, Planner Dataset,
**Staffing Calculator**, Default Settings, Upload Shrinkage/Attrition, Help.

### Roles

Roles come from the identity provider, either tenant-wide (`capacity.planner`) or for one business
area (`capacity.planner@Retail`).

| Role | Can do |
|---|---|
| `capacity.viewer` | Read plans, reference data and dashboards; Staffing Calculator |
| `capacity.recruiter` | Viewer + record hiring results (requisitions, offers, joiners, early drop-outs) for new-hire classes of plans in the business areas granted. Fails every planner check, so plans, settings and uploads stay read-only. Enforced by RLS on `app.hiring_actuals` (migration 003) |
| `capacity.planner` | Viewer + create/edit plans and upload reference data (in the business areas granted) |
| `capacity.admin` | Planner + delete any plan, approve/reject plans (not their own submissions), manage dimensions, read the audit log |

## 2. High-level architecture

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| EDGE[CDN + WAF<br/>DDoS, bot & rate rules]
  U <-->|OIDC Auth Code + PKCE| IDP[Identity provider<br/>MFA, Conditional Access, role groups]
  EDGE --> WEB[Next.js server<br/>pages + /api proxy<br/>per-request CSP nonce]
  WEB -->|private network<br/>/api/* proxy route| API[FastAPI<br/>JWT verify, RBAC, validation]
  API -->|JWKS| IDP
  API -->|TLS verify-full<br/>role: capacity_app| DB[(PostgreSQL<br/>RLS FORCED<br/>audit triggers)]
  API --> LOG[Logs / SIEM]
  CI[CI: tests, SAST, SCA,<br/>secret & image scans] --> REG[Registry] --> WEB & API
```

| Layer | Technology |
|---|---|
| Frontend | Next.js 16 (App Router), React 19, TypeScript; UI ported 1:1 from CAP-CONNECT `web/` |
| Auth (browser) | `oidc-client-ts`, Authorization Code + PKCE, tokens in memory |
| API | Python 3.13, FastAPI, Pydantic, PyJWT, psycopg 3 (pooled) |
| Calculation engine | Pure Python (`backend/app/calc/engine.py`), unit-tested; the business-area cost optimiser solves a mixed-integer programme with HiGHS (`scipy.optimize.milp`, offline, hash-locked) |
| Database | PostgreSQL 16 with forced Row-Level Security |

The browser only talks to the Next.js origin; `/api/*` is forwarded by a server-side proxy route (which reads `BACKEND_URL` at runtime) to the API on
the private network, so no CORS is needed and the API is never exposed directly.

## 3. Request lifecycle (every GET, POST, PATCH)

```mermaid
sequenceDiagram
  participant B as Browser
  participant N as Next.js
  participant A as API
  participant D as PostgreSQL
  B->>N: /api/... + Bearer token + X-Request-ID
  N->>A: proxy route (private network)
  A->>A: trusted host · body limit · rate limit · request ID
  A->>A: verify JWT (JWKS signature, iss, aud, exp, alg allow-list)
  A->>A: role gate (viewer to read, planner to write, admin for registry/approve)
  A->>A: schema/shape validation, size caps
  A->>D: BEGIN; SELECT app.begin_request(iss, sub, tenant, name, email, roles[])
  D->>D: JIT-provision user, sync memberships from token, SET LOCAL context
  A->>D: parameterised queries only
  D->>D: RLS: RESTRICTIVE tenant policy AND business-area role policy
  D->>D: triggers: history lock, immutable ownership, server-stamped tenant, audit row
  A->>D: COMMIT (context discarded with the transaction)
  A-->>B: JSON + security headers + X-Request-ID
```

Authorisation is enforced **twice**: the API gate, and PostgreSQL itself. A missing check in API
code cannot expose another tenant's or business area's data.

## 4. Security controls by layer

### 4.1 Client
| Control | Status |
|---|---|
| OIDC Authorization Code + PKCE; public client (no secret in browser) | ✅ `frontend/lib/auth.ts` |
| Access tokens in memory only; `credentials: 'omit'`; no cookies, so no CSRF surface | ✅ `frontend/lib/api.ts` |
| Every page gated until a session exists (`AuthGate`) | ✅ |
| API client only calls relative `/api/` paths | ✅ |
| Per-request **CSP with nonce + strict-dynamic**, frame-ancestors none, base-uri none, object-src none | ✅ `frontend/proxy.ts` (verified in production build) |
| HSTS, nosniff, DENY framing, no-referrer, COOP, Permissions-Policy | ✅ `frontend/next.config.js` |
| No external calls with personal data (replaced ui-avatars.com with local initials) | ✅ `frontend/lib/avatar.ts` |
| CSV and Excel exports neutralise spreadsheet formula injection (CWE-1236) in header cells and values, also after leading spaces | ✅ tested (`frontend/lib/csv.ts`, plan Excel export) |
| Same-origin `/api` proxy: forwards one client address (`X-Forwarded-For` counted `TRUSTED_PROXY_HOPS` from the right, never the client-typed left-most entry); caps request bodies (`MAX_BODY_BYTES`) whatever the framing | ✅ unit-tested (`frontend/lib/proxy-guard.ts`, `npm test`) |
| No production source maps; `x-powered-by` off | ✅ |
| Fonts self-hosted (`@fontsource-variable/*`); no third-party font CDN, so CSP needs no external origins | ✅ `frontend/app/layout.tsx` |
| Theme boot script carries the per-request CSP nonce | ✅ `frontend/app/layout.tsx` |
| WCAG 2.1 AA checked with axe-core on the main pages and a plan page in light and dark themes (0 violations) | ✅ `frontend/scripts/a11y.mjs` (CI job `a11y`) |

### 4.2 Edge & network
| Control | Status |
|---|---|
| TLS 1.2+, WAF (OWASP CRS), DDoS protection, gateway rate limits per IP and per token | 📋 |
| API and DB in private subnets; only the Next.js server can reach the API | 📋 (compose models this with a private network) |
| Egress allow-list (API → IdP JWKS and DB only) | 📋 |

### 4.3 API
| Control | Status |
|---|---|
| Authentication on every endpoint except `/api/health` | ✅ tested |
| JWT: RS/ES/PS algorithms only; `alg=none` and HS256 key confusion rejected; `exp`/`iat`/`sub`/`iss`/`aud` required; audience always verified | ✅ tested |
| Token verification and JWKS fetches run in the worker thread pool (5 s JWKS timeout, 1 h key cache), never on the event loop | ✅ tested |
| Role gate per endpoint; unknown role strings ignored; BA-scoped roles supported | ✅ tested |
| Auth cannot be disabled outside `APP_ENV=development`; startup fails without `OIDC_ISSUER` or `OIDC_AUDIENCE` | ✅ tested |
| Input validation: types, ranges, allow-listed settings keys, row/size caps, plan span ≤ 156 weeks | ✅ |
| Uploads: extension allow-list, size cap enforced on the byte stream before spooling, UTF-8, **zip-bomb guard** for .xlsx (whole file 100 MB unpacked; the shared-string and worksheet parts are found by content type, as openpyxl finds them, not by file name: shared strings 32 MB and every `si` element counted against the cell cap, each sheet 64 MB, any other part 32 MB), column (1,000), cell (2,000,000) and row caps (too many rows is refused, never cut short), one file parsed at a time per person and per API key, at most 2 spreadsheets parsed at once per process (503 + Retry-After after 30 s); parsing in a worker thread, no DB connection held while parsing | ✅ tested |
| Profile photo: PNG/JPEG/WebP data URL only, ≤ 256 KB (no `javascript:` / remote URLs) | ✅ tested |
| Separation of duties: you cannot approve/reject a plan you submitted | ✅ tested |
| Security headers, trusted hosts, docs disabled in production | ✅ tested |
| Body limit counted on the ASGI receive stream (chunked bodies included), 413 before parsing or authentication; tighter cap for multipart uploads | ✅ tested |
| Sign-in before the body (round 7, RA7-5): every /api request except health and the API-key push route needs a valid bearer token before anything reads its body (`security.AuthGateMiddleware`, token verified off the event loop); JSON bodies are bounded by structure (`api_route.GuardedRoute`: at most 500,000 objects/arrays, counted before parsing; parsed in a worker thread; 1 MB for routes that only take a few fields) | ✅ tested |
| Rate limits: per client address for requests that are not signed in, per signed-in user / API key after sign-in, and a 10× per-address backstop for signed-in traffic (RA7-6: users behind one balancer or NAT address are not limited together), in process | ✅ tested |
| Personal details: viewers/recruiters see only allow-listed roster/headcount columns (plus tenant-admin "visible columns"); everything else hidden on screen, in exports, history and baselines | ✅ tested |
| Colleague names: current name resolved from the user id; never an e-mail for viewers; "renamed" marker when a self-chosen name differs from the identity provider's | ✅ tested |
| Errors: generic 500s; DB permission errors map to 403/409 without internals | ✅ |
| Request ID + one audit log line per request (who, what, status, latency) | ✅ |
| Containers: non-root, read-only FS, dropped capabilities, no-new-privileges | ✅ Dockerfiles/compose (📋 orchestration policy) |

### 4.4 Database (Row-Level Security)
| Control | Status |
|---|---|
| RLS **enabled and forced** on every table (owner included) | ✅ tested |
| RESTRICTIVE tenant isolation on every table | ✅ tested |
| Business-area policies per command: SELECT viewer · INSERT/UPDATE planner · DELETE admin (plans: nobody, only the soft delete) | ✅ tested |
| Soft delete only via `app.soft_delete_plan()`: admin of the BA or the creating planner | ✅ tested |
| History plans and their tables are immutable (trigger) | ✅ tested |
| Ownership columns immutable; `tenant_id` and `updated_by` server-stamped | ✅ tested |
| `created_by` must be the caller (no impersonation) | ✅ tested |
| Registry datasets (dimensions, scope tags) admin-only | ✅ tested |
| Users may edit only their own name/photo (column grants + trigger) | ✅ tested |
| **Fails closed**: no request context → zero rows everywhere | ✅ tested |
| Identity can't hop tenants; inactive users refused | ✅ tested |
| Separate roles: `capacity_owner` (NOLOGIN, migrations), `capacity_app` (runtime, no BYPASSRLS, least privilege) | ✅ tested |
| Append-only audit log via SECURITY DEFINER trigger; app cannot insert/alter it | ✅ tested |
| SECURITY DEFINER functions pin `search_path`; `PUBLIC` privileges revoked | ✅ |
| Encryption at rest (KMS/CMK), TLS verify-full, IAM DB auth, PITR backups, pgaudit | 📋 |

### 4.5 Secrets, identity, supply chain, monitoring
| Control | Status |
|---|---|
| No secrets in code/images; `.env*` ignored; gitleaks in CI | ✅ |
| CI: unit + API + **API-with-database RLS** tests, Bandit (medium+ fails), pip-audit, npm audit, Trivy | ✅ `.github/workflows/ci.yml` |
| Supply chain: hash-locked Python requirements (`--require-hashes`), base and CI images pinned by digest, Actions by commit SHA, Dependabot (pip, npm, Docker, compose, Actions); CI fails on unhashed requirements, `:latest` images or tag-pinned actions | ✅ |
| IdP: MFA, conditional access, short token lifetime, role groups with access reviews | 📋 |
| Image signing + admission policy | 📋 |
| Ship request + DB audit logs to SIEM; alert on 401/403/429 spikes and RLS refusals | 📋 |

## 5. Data model & Row-Level Security

```
tenants ─< users ─< memberships (business_area | '*', role)
tenants ─< plans (business_area, …, plan_type, status) ─< plan_tables (name, rows jsonb)
tenants ─< datasets (kind, scope_key, rows jsonb)     settings, holidays, ts_<channel>_<kind>,
                                                        fte_demand, budget, headcount, roster,
                                                        new_hire, shrinkage, attrition, registries
tenants ─< activity (feed)          audit_log (append-only, trigger-written)
tenants ─< cost_settings (scope_key, versions jsonb)   planners/admins only (migration 007)
tenants ─< datasets kind deflection_initiatives (scope_key = BA)   automation / deflection levers (§6.5)
plans ─< plan_baselines (kind approval|manual, outputs, inputs, summary; immutable)
tenants ─< api_keys (hash only) · data_feeds (encrypted credentials) ─< feed_runs
tenants ─< dq_results (kind, scope_key, status, issues)
users   ─  notification_prefs (own row; encrypted Teams URL) ─< notification_outbox
```

* **Context.** `app.begin_request(...)` runs first in every request transaction, after the API has
  verified the token. It provisions the user just in time and **syncs their memberships with the
  roles in the token** (migration 013: only added, removed or changed roles are written, so the audit
  log records real grants, role changes (UPDATE) and revocations, not every request), so the IdP stays
  the source of truth. Business areas are matched ignoring case and surrounding spaces everywhere
  (`app.has_ba_role`, datasets, costs, data quality, notifications, API checks). It also keeps the
  identity provider's name (`users.idp_name`) next to the self-chosen display name. It then sets
  transaction-local `app.user_id` / `app.tenant_id`. It never waits for a row lock held by the same
  person's other requests (migration 014: the `last_seen_at` refresh, at most once a minute, uses
  `FOR UPDATE SKIP LOCKED`), so one slow request (PDF pack, drift) does not freeze the person's other
  tabs.
* **Plan tables** store computed grids per grain (`fw`, `fw_day`, `upper_month`, …), planner inputs
  (`input_<grid>`: only the cells a planner changed), the roster (`emp`), classes (`nh_classes`),
  notes, scenarios, what-if and approval state. All of these inherit the plan's business-area RLS.
  A change that reads one of these lists and writes it back whole locks the plan row first
  (`planning._lock_plan`, as the optimiser's Apply does) and reads after it, so two people saving at the same
  moment both keep their change. Lock order: the plan row, then its table rows.
  One exception, read-only and aggregated (migration 015): `app.site_training_load` (SECURITY DEFINER, owner-only
  SELECT policy on `nh_classes` rows) returns trainees and classes in training per site and week over every
  business area of the caller's tenant, for planners only, so the optimiser does not over-book a site's trainers;
  no names, plans or business areas leave it.
* **Known residual risk.** Code able to run arbitrary SQL as `capacity_app` could call
  `begin_request` with another identity. Mitigations: parameterised queries only (Bandit-checked),
  no dynamic SQL from input, code review, and the DB audit trail. The next hardening step is a
  signed context token (HMAC key held only by a SECURITY DEFINER function).

## 6. Calculation method

All demand is converted to **hours per day**, then rolled up. FTE for any period = hours ÷ paid
hours per FTE in that period:

| Grain | Paid hours per FTE |
|---|---|
| Interval | interval length (demand = concurrent agents) |
| Day | plan FT weekly hours ÷ working days (the Settings "hours per FTE" value is not used, so day and week agree) |
| Week | plan FT weekly hours (available: × open working days ÷ working days, see holidays) |
| Month | FT weekly hours ÷ working days per week × working weekdays covered (available: closed holidays excluded) |

**Holidays** (`datasets` kind `holidays`, rows `{date, name, closed}`; a row without `closed` is closed). A *closed*
holiday is paid but unavailable (100% shrinkage that day): FTE inputs still convert to hours with the paid hours above,
but requirement and overtime FTE divide by the *available* hours (`Ctx.avail_hours`: paid hours less closed holidays),
and the SL-at-supply hours shrink the same way, so a week equals the sum of its days. An *open* holiday only blocks
leave placement (`leave_year`, `training_hours`); demand and staffing are unchanged. Scopes merge least to most
specific and the more specific flag wins for a date (`loader.holiday_sets`). Baselines freeze `open_holidays` too.

Coarser inputs are spread evenly over the period's working days (closed holidays excluded), so totals are
preserved at every grain. Each day uses its finest row (`engine._finer_days`): a day, week or month
total counts only for days no finer row covers, never on top (docs/specs/0004). The plan is computed at the grain the demand arrives in and can be viewed
at that grain or any coarser one.

**Supply** is a daily FTE built from:
* the plan roster (part-timers weighted, LOA and leavers excluded, team leaders counted separately);
* new-hire classes moving through training → nesting (nesting productivity curve) → production,
  with training and nesting throughput (the only losses before production: attrition, flat or by
  tenure, starts at the production start; `engine.class_throughput` is shared with the hiring solver);
* days between two phases count as the ramp-up, for roster agents and classes alike (docs/specs/0004);
* planned attrition on future weeks (plan override, then settings annual % ÷ 52, where 0 means no
  leavers, then, when that is blank, the uploaded history);
* tactical HC overrides, which re-base the projection;
* overtime hours.

Monthly demand is converted with the same paid hours, so a monthly FTE figure round-trips exactly and a
flat weekly requirement reads the same in every month.

**FTE demand: productive vs total.** Settings › Data uploads (FTE demand) records which figure the forecasting team
supplied. If the file carries its own shrinkage %, both figures are kept as given. Otherwise the other
figure is derived inside each plan from that plan's effective-dated Settings shrinkage, so a Settings
change flows straight into the plan.

**Supply model upgrades** (`backend/app/calc/supply_model.py`, all stored as ordinary effective-dated settings
under the existing `datasets` RLS, so no new table or migration; BA/site scopes need planner rights in that BA,
global/location scopes a tenant admin; `POST /api/forecast/settings` rejects malformed values with 422 and reasons):
* *Attrition by tenure* (`tenure_attrition_bands`): weekly (or annual ÷ 52) rates per band, months → weeks at 52/12.
  Each cohort (roster agent by hire date, else first phase date, else longest-serving band; class by training start)
  erodes on each Monday after today at its band's rate for tenure week k (tenure counted from hire / class start),
  from its production start: survival is re-based on the production start, because losses in training and
  nesting are the throughput % (no double counting). Agents without a known production start erode in every
  phase as before. Tenure suggestions leave out leavers before production and agents still ramping up. A typed weekly
  "Planned Attrition %" overrides the bands for that week; the what-if attrition dial adds to every band. No bands =
  the flat model, unchanged. The Attrition grid adds leavers by band and HC before/after attrition.
* *Leave and training calendar* (`leave_*`, `training_events`): the allowance is placed on working, non-holiday days of
  the leave year by weight (monthly phasing × peak multiplier, 0 in blackouts), with an optional daily cap
  (water-filling; unplaceable days are warned about). Weekly Planned Leave % = leave days ÷ working days per week;
  Training % = Σ hours × share × covered working days ÷ week working days ÷ FT hours. With a calendar, planned
  shrinkage = channel % (now "other") + leave + training; without one, the flat % as before.
* *Hiring limits* (`hiring_*`): the hiring solver (`solve_hiring`) respects trainer capacity (trainees and classes in
  training at once), classroom seats, class size min/max, weeks between starts, recruiting lead time, start weekdays and
  blackout weeks, counting existing classes; it moves classes earlier or splits them, and reports each unclosed week
  range with the binding constraint. Classes are sized as starters: keep(start, prod, week) = training ×
  nesting throughput at the class start × attrition survival from production (typed %, tenure bands re-based at
  production, or the plan's flat rate), so applied classes close the gap; each class reports expected graduates
  and trainee FTE-weeks, which close-the-gap prices.
* Read-only helpers: `POST /api/forecast/settings/supply-preview` (tenure curve, weekly leave/training %, warnings) and
  `GET /api/forecast/settings/tenure-suggestions` (aggregated counts only, under the caller's RLS; tenant-wide leaver
  rows filtered to readable business areas).

**Settings effective dating.** A scoped setting (location, BA/SBA/channel, site) applies from its
effective date; earlier weeks use the next broader scope. The organisation-wide (global) baseline also
covers dates before its first version.

**Shrinkage uploads** are kept per week, business area, sub business area and channel; uploading one
channel never replaces another. Back-office in-office shrinkage is measured against time-to-work hours.

### Shared rules (one implementation each, enforced by tests/test_guards.py)

| Rule | Use | Instead of |
|---|---|---|
| Scope names match ignoring case and spaces | `app.scope`: `name_key`, `same_name`, `name_set`, `scope_norm`, `rows_by_scope` (datasets per scope key), `sql_name` (SQL side) | `.lower()` / `.strip().lower()` / exact `ds_get` keys; substring matches |
| One stored copy per scope, whatever the spelling | `store.stored_scope_key` inside `ds_get`/`ds_put`; plan create/edit reuse the existing spelling (migration 017 merged old variants) | a key built from the typed spelling |
| Uploaded data belongs to its business area | `app.scope.row_in_scope` (row must name the plan's business area; blank or "All" below it is business-area-wide); `loader.attrition_rows_for`, `schedule_rows_for`, `engine.shrinkage_rows_for`; tenant-wide upload reads in `calc/` are marked `# guard: scope-filtered` | falling back to other business areas' or organisation-wide "All" rows |
| Forward-looking numbers start now | `calc.periods.forward_start(grain)`: hiring need, allocation, dimension balance, lending and Ops peak hiring need count the current period and later; a `portfolio()` call that shows a chosen range is marked `# guard: whole span` | averaging past weeks into what still has to happen |
| Totals use the plan of record | `store.plans_of_record` (= `list_plans(status="current")`); SQL that includes alternatives is marked `# guard: active plans` | `status IN ('current','draft')` |
| Settings ranges | `engine.GENERAL_SETTING_RULES`, checked on save and served at `GET /api/forecast/settings/rules`; the Settings form reads its limits from there | limits typed into the form |
| CSV exports | `frontend/lib/csv.ts` `toCsv` (headers and values neutralised and quoted) | a page's own CSV writer |

### 6.1 Aggregation rules (every page that combines numbers)

| Where | Rule |
|---|---|
| Which plans | every page that adds plans together (roll-ups, Operational Dashboard, alerts, rebalancing, allocation, optimiser, site trainer load, BA PDF pack, tenure-rate suggestion) uses `status = 'current'`, the plan of record per scope. Save-As alternatives (`draft`) are listed by the workspace (`status=active`) but never added in; roll-ups report `alternatives_excluded`. A plan is calculated whatever its volume (`app/erlang.py`: the incomplete gamma function instead of the agent-by-agent walk for large teams); the upload check `huge` (`app/dq.py`) lists volumes that would need over 10,000 agents before they are saved. A plan that still cannot be calculated is left out of roll-ups and named in `excluded` (B21-10) |
| Completed weeks (spec 0006) | `FTE Over/Under vs Actual` and `FTE Required @ Actual Volume`: actual volume × actual AHT ÷ (1 − actual shrinkage) per channel, `engine._actual_requirement`; a missing actual is the planned figure, named in `meta.planned_used`. A period with no completed week is blank. Handling capacity, backlog, service level and productive FTE of a completed week use its actual shrinkage too (`Ctx.worked_shrink`, spec 0008) |
| Levels: FTE, headcount, ratios, seats (spec 0008) | the average over the period's open working days (`Ctx.level_days`); roll-ups weight each plan by the days it covers, counted on its own working days (`meta.workdays`, `_span_weights`, spec 0009; `calc/hours.py` reads the days and hours, spec 0010). Pay is spread over `Ctx.pay_days` |
| Weeks (spec 0011) | stored and added up by name, a Monday; each business area's `week_start` decides which seven days the name covers (`Span.shift`, `util.week_shift`). The engine works on real days and names weeks on the way out |
| Plan, week → month | hours re-divided by the month's paid hours (above), never an average of weeks |
| Operational Dashboard, Planner Dataset | plans computed at the selected grain (day, week, month), summed per period, then averaged across periods; quarter/year average their months. FTE is a level, so daily values are never averaged into weeks (that would count back-office weekends as zero) |
| Business-area roll-up (Plan › BA view) | volumes, hours, FTE, headcount summed; AHT/SUT volume-weighted (SUMPRODUCT); percentages, ratios, occupancy and service level weighted by each plan's required FTE; recruitment achievement and seat utilisation recomputed from summed numerator and denominator |
| Operational Dashboard tabs | one filter set for every tab; Attrition & Shrinkage and Budget vs Actual combine plans with the business-area roll-up rules (hours, leavers, FTE summed; percentages FTE-weighted) |
| Hiring Cadence | planned hires = graduates of plan classes starting in the window; achievement % = joined ÷ planned over classes already started; in pipeline = accepted offers not yet joined for classes not started; class status: joined (started) or accepted (upcoming) ÷ planned — on track ≥ 95%, watch ≥ the alert threshold (Settings, default 80%), at risk below |
| Hiring need everywhere | sum of each plan's own shortfall (gross); net over/under nets surpluses against shortfalls |

### 6.2 Cost view and service level at projected supply

**Cost settings** live in `app.cost_settings` (migration 007), not in `app.datasets`, because datasets are
readable by viewers. One row per scope, holding effective-dated versions: `global` (tenant-wide defaults,
reporting currency, conversion rates), `site|<Site>`, `<BA>` and `<BA>|site|<Site>`; a plan merges them in that
order (`backend/app/calc/cost.py`). RLS (FORCED, RESTRICTIVE tenant policy):

| Scope | Read | Write |
|---|---|---|
| `global`, `site|…` | planner or admin in any business area (`app.has_any_role('capacity.planner')`) | tenant admin |
| `<BA>`, `<BA>|site|…` | planner or admin in that business area | planner in that business area |

Viewers and recruiters read no cost rows. The API applies the same rule (`routers/cost.py: can_see_costs`): the
plan compute response, close-the-gap, scenario and plan compare, roll-ups and the Excel export carry costs only
for planners/admins of the plan's business area (roll-ups: of every plan included). Cost rows are never written to
`plan_tables` (the saved snapshot viewers read). The activity feed records that cost settings changed, never the
figures; the audit log (tenant admins only) keeps the full before/after.

**Cost rows** (plan currency, summed day by day so day/week/month agree): Supply = FTE in production × annual ÷ 52 ÷ the operation's working days per week, on each of them (spec 0009);
Overtime = OT hours × OT rate (rate, or annual ÷ 52 ÷ FT hours × premium); Hiring = people hired (joined incl. early
drop-outs, else planned) × cost per hire + trainees/nesting (who stayed) × daily cost; Total; Cost of FTE Gap = the
week's max(required − supply, 0) × daily cost on each working day of the week (netted within the week, so month = Σ weeks); Budgeted,
Actual and Actual vs Budget. Roll-ups and plan compare convert with today's conversion rate into the reporting currency.
Budgets are uploaded in Settings › Data uploads › Budget (`/budget` redirects there).

**Ops Dashboard › Cost** (`hub.cost_tab`) sums the cost rows of the filtered plans of record for the days inside the date
range only (`periods.flow_in_range`: flows are clipped by day, so the total is the same at D/W/M/Q/Y; edge periods are
reported in `partial_periods`). Costs are shown for business areas where the caller is a planner or admin. The plan page
links to it with the plan's scope and dates. Agency is offered only where an agency rate applies and the scope's
`agency_available` setting is not false (a captive site or business area under an organisation-wide rate).

**Close the gap** (`POST /api/planning/plan/close-gap`) compares hiring (the hiring plan's limit-aware solve, `supply_model.solve_hiring`, with no buffer),
overtime (total overtime, planned + extra, capped at a max % of contracted non-overtime supply hours), agency and a
blend for the shortfall from this week on. Read-only:
no writes, no approval change.

**Business-area cost optimiser** (`backend/app/calc/optimiser.py`, `routers/optimiser.py`; Capacity Roll-up › Optimise cost).
One mixed-integer programme over every current plan of a business area (optionally one sub business area, LOB or site),
from this week to each plan's end, in the reporting currency. Decisions per plan and week: starters in new-hire classes
(integer, with a class count for min/max size and the minimum weeks between starts; no start before today + recruiting
lead time or in blackout weeks), overtime FTE (≤ (max overtime % × contracted hours − planned overtime) ÷ FT hours, as
close-the-gap), agency FTE (from the agency lead time on), FTE lent from a team with spare (supply − required) to a compatible team
(same channel AND same site by default; teams sharing a `cross_skill_group` setting are compatible across sites and
countries; the run option `allow_cross_site_lending` drops the site from the default), at most Max Lend % of the spare, never
from Locked Critical Teams, delivering Cross-Skill Efficiency %, and unmet FTE-weeks. Coverage per plan and week:
Σ starters × keep(start, week) + overtime + agency + efficiency × borrowed + unmet ≥ coverage target × required − supply,
where keep is the hiring solver's own figure (throughput, attrition from production, ramp-up; `_hiring_context.coefs`,
equal to `keep` by test), so hires persist and erode. A starter costs cost per hire + trainee pay (training weeks +
training pass rate × nesting weeks) + salary × keep to the plan end, as close-the-gap prices a class. Trainer capacity /
classroom seats (the lower) and concurrent classes are shared by the plans at one site, counting the classes of EVERY
current plan at the site in any business area through `app.site_training_load(sites, from, to)` (migrations 015/016: SECURITY
DEFINER, `search_path` pinned, planners/admins only (42501), always the caller's tenant; returns only site, week,
trainees and classes in training; an owner-only SELECT policy on `plan_tables` rows named `nh_classes` lets it read them).
An optional `loan_cost_per_fte_week` prices each FTE-week lent (paid by the borrower, in the Lending line).
Objective: in cover-all mode two solves (spec 0005): the fewest unmet FTE-weeks, then the lowest lever cost at that
cover, so infeasible weeks are reported with their binding constraints; with a typed price per unmet FTE-week, one solve
of lever costs + price × unmet. HiGHS runs with a time limit (default 5 s) and a 0.1% relative cost
gap and returns the best solution found with its gap and a note when the limit was reached; the whole run has a budget of
the time limit + 10 s for loading, loans are indexed by receiver/donor week, at most 10 donors per receiver-week are
considered and models above 200,000 decisions are refused (422). Run loads all inputs in one short transaction and
returns the connection before solving; one run per person at a time (429). The comparison is the sum over plans of
close-the-gap's blend with the same target and levers; in priced-unmet mode the blend may also leave a week short at the
same penalty (`close_gap(..., unmet_penalty=)`) and both totals include penalty × unmet FTE-weeks; in cover-all mode the
saving is null (with a note) when the two cover different FTE-weeks. Run is read-only (no writes, approval unchanged) and limited to planners/admins of
the business area (403; viewers and recruiters never see it). Apply (planner rights in every plan, else 403) appends
tentative classes (`source_system_id = ba-optimiser`, training/nesting weeks from the plan's settings) and, if asked, adds
the overtime hours to the plan's `Overtime Hours (#)` input; that is an edit, so submitted / approved plans return to
Draft. Each plan in a run carries a `version` (hash of the plan's `updated_at` and its input tables' latest `updated_at`
and count); Apply locks the plans and refuses with 409 if any version changed, so a run is applied once; nothing to write
→ 422; levers must be JSON booleans. Agency and loans have no input row and stay recommendations. `cross_skill_group` is
an ordinary effective-dated setting under the existing `datasets` RLS. Engine results are unchanged (the optimiser only reads them).

**Projected Service Level** (one row; Volume Based Voice/Chat, Outbound on the Erlang model): productive agent-hours per
week from projected supply are scheduled to the forecast's shape (days by required hours, intervals by required agents)
and Erlang C gives SL and ASA per interval (or per day for daily/weekly/monthly volume); periods are contact-weighted.
Fractional agents are interpolated between the whole-agent results (RB5-6). Daily/weekly/monthly Voice and Chat volume
is also *sized* with the queue model per interval of the open day (`daily_volume_sizing` = `erlang`, default; `linear`
keeps workload ÷ occupancy for long-range capacity, RB5-7), so the requirement and this row use one model.
Rows: Projected Service Level, Projected ASA (s), Projected SL Gap vs Target (pts). Outbound linear and multi-channel
plans have no inbound SL (blank). Back Office keeps its % within TAT. **Projected Handling Capacity** uses the
requirement's own work content and utilisation per channel (voice AHT / occupancy cap; chat AHT ÷ concurrency / chat
utilisation; outbound connect-rate-weighted seconds per attempt / outbound utilisation) with each working day's Settings and shrinkage, so a plan staffed exactly to a
workload ÷ occupancy requirement shows capacity = forecast (with queue-model sizing, small queues show spare capacity). The Home Service Level / Handling Capacity cards and roll-ups read these rows.

**Queue model: Erlang C or Erlang A** (Voice and Chat; `app/erlang.py`). Settings keys (same effective-dated,
scope-keyed `settings` dataset as every channel parameter, so the same write rules: tenant admins for global/location,
planners of the BA for BA scopes; no new table or migration): `queue_model_voice|chat` (`erlang_c` default /
`erlang_a`), `patience_sec_voice|chat` (mean time to abandon, > 0), `max_abandon_rate_voice|chat` (fraction, optional).
Validated on save (422 with reasons). Erlang A is the M/M/N+M queue (exponential patience): P(wait), P(abandon),
SL = answered within T ÷ offered, ASA of answered calls and occupancy of answered work, computed in log space from
Erlang B and the incomplete gamma function (series / continued fraction) with a Gauss–Legendre integral for ASA, so
10,000 agents and very long patience are stable. Required agents = smallest N meeting the SL target and the abandon
ceiling within the occupancy cap (first guess = the last answer for the same targets scaled by traffic, else Erlang C's; gallop + bisection; evaluations
memoised, ASA skipped where not shown). It is usually below Erlang C but can exceed it when patience is shorter than
the SL threshold, because abandons before the threshold count as misses (SL = answered within T ÷ all offered; e.g.
100 calls/30 min, AHT 120 s, 95% in 60 s, patience 5 s: C 10, A 11). It replaces Erlang C in
the interval requirement, Projected Service Level / ASA and the interval view; two rows are added only when it is on
(Projected Abandon %, Abandon % at Required; contact-weighted, rates not summed in roll-ups) and `meta.queue_model`
lists the channels/weeks it applies to. Off = byte-identical output (tested against the previous engine). Multi-channel plans keep each channel's queue in
the interval slot (`_queues`): the interval view blends SL by contacts and shows abandon rows per Erlang A channel. Settings
are part of the calculation cache key through the settings-version fingerprint. Outbound keeps its dialler model.

### 6.3 Hiring results and alerts

HR records results per new-hire class in `app.hiring_actuals` (FORCE RLS: tenant isolation, read with
the plan, write as recruiter/planner/admin for the plan's business area, delete as planner; audited,
server-stamped). Once joiners are recorded, **joined − early drop-outs** replace the class's planned
graduates in the plan's supply, and the plan's New Hire table shows planned vs actual and recruitment
achievement.

Alerts (`backend/app/routers/alerts.py`) are computed on demand from the plans the caller can read:
shortfall above `alert_shortfall_fte` in the next 12 weeks (gross, per plan); projected supply more than
`alert_budget_variance_pct` off budget; new-hire classes below `alert_achievement_pct`; FTE demand
missing, or running out within 4 weeks and before the plan's last week; shrinkage older than `alert_stale_days`. Thresholds resolve per
plan scope like any setting (site › BA/SBA/LOB › location › global), so a team can be stricter than the
organisation default. Snooze is per person, stored on the caller's own `app.users.profile` row (which only
they may update); every alert carries a signature of its key numbers and comes back early when that
changes. The top-bar bell shows the count (cached for 5 minutes in the browser session).

### 6.4 Roll-ups (Capacity Roll-up page)

`POST /api/planning/rollup/hierarchy` sums current plans along one of two hierarchies:

* **Business:** Organisation › Business Area › Sub Business Area › LOB (channel) › Site
* **Location:** Organisation › Location › Site

Each plan is first computed at week or month grain, then added up per period:

* required and supply are summed, and **net over/under** = Σ supply − Σ required, so a surplus in
  one plan offsets a shortfall in another;
* **hiring need** = Σ per-plan max(required − supply, 0), so a shortfall is never hidden by a
  surplus elsewhere (people can't always move between scopes).

The query runs inside the caller's RLS context, so a planner scoped to one business area sees a
roll-up of only that area's plans; nothing is aggregated server-side across scopes they can't read.

### 6.5 Automation & self-service deflection

**Data.** Initiatives are business-area data in `app.datasets` (kind `deflection_initiatives`, scope key = the business
area, rows = the initiatives), so the existing dataset RLS applies unchanged and no migration is needed: viewers and
recruiters of the business area read them (`can_read_dataset`), planners there insert/update/delete them
(`can_write_dataset`; the API checks `store.check_dataset_write` first for a clear 403); other business areas and tenants see
nothing. API: `GET/POST /api/deflection/initiatives`, `POST /api/deflection/initiatives/delete` (planner role + BA check,
422 with every reason from `calc/deflection.validate`), `POST /api/deflection/preview` (read-only ramp curve) and
`GET /api/planning/plan/deflection` (summary card; cost only for planners/admins of the plan's business area). Changes are
written to the activity feed with the business area as scope. Like a Settings change, they are reference data: they do not
reopen approved plans. Save and delete take a tenant-scoped transaction advisory lock before reading the business area's
list (the list is written back whole, so concurrent saves would otherwise lose one), and each save stamps a `version`;
an edit or delete sent with an out-of-date `version` is refused with 409. Start and end dates are bounded to
2000-01-01…2100-12-31 (422).

**Maths** (`backend/app/calc/deflection.py`, `engine.py`). rate_i(day) = target_i × ramp(t), t = days since start ÷ (ramp
weeks × 7) capped at 1, ramp = t (linear) or 3t² − 2t³ (S-curve); 0 before the start and after the end date. Initiatives on
one channel combine as 1 − Π(1 − rate_i); for channel shift each is credited combined × rate_i ÷ Σ rate_j. The combined rate
multiplies the **forecast** only (volume, billable hours, transactions, or FTE demand) per day before the requirement is
calculated (multi-channel Billable Hours / FTE Based / Transaction plans: Σ_channel share_c × rate_c, share = the channel's
share of the week's uploaded billable work, equal shares when the week has typed values only), so every grain (interval, day, week, month) agrees; never actuals, tactical forecasts or days before the current
week. Shifted contacts (source channel forecast in the target plan's scope × attributed rate × shift %) are merged into the
target channel's forecast rows (same interval/day/week/month row, else a new day row) at that row's AHT unless the initiative
gives one (volume-weighted). FTE Saved by Deflection = requirement of the same inputs without any initiative − requirement
now (recomputed, so Erlang is exact; negative on a plan that only receives shifted work). Cost Saved by Deflection = the
week's FTE saved × daily cost on each day of the week (like Cost of FTE Gap). Rows appear only on plans an initiative
applies to; plans without one are byte-identical to before (tested against the previous engine).

**Plan of record vs what-if.** Saved initiatives drive the plan of record, the calculation cache (`deflection` and
`shift_rows` are hashed inputs), baselines (frozen and thawed; drift driver **Deflection**), roll-ups (FTE saved summed, so
shifts net out; hierarchy roll-up series `fte_saved_by_deflection`), exports, the solver and close-the-gap (their requirement
is already net). The personal what-if key `deflection_delta` (−100…100 percentage points) moves every initiative's target and
can be saved in scenarios.

### 6.6 Baselines, drift, change history and the PDF pack

**Baselines** (`app.plan_baselines`, migration 008) freeze a plan of record (never a personal
what-if): `outputs` (upper and lower grids at week and month), `inputs` (the calculation input
bundle with settings versions; dated rows clipped to a year before the plan start through its end,
plus the last 8 attrition rows, which gives identical numbers; roster and shift schedule with personal
columns blanked, shrinkage rows limited to the plan's own) and `summary` (key inputs in plain numbers).
At most 50 `manual` baselines per plan (API 422). An `approval` baseline
is written inside the approve transition; planners take `manual` ones. RLS: FORCE, RESTRICTIVE
tenant policy; SELECT = viewer of the plan's business area (`can_access_plan`); INSERT = planner
there, `created_by` server-stamped and checked; no UPDATE grant (and a trigger refuses updates);
DELETE = admin of the business area and `kind = 'manual'` only — approval baselines can go only
with their plan (cascade). Inserts and deletes are audited by their own trigger with a compact row
(the jsonb payloads are not copied into `audit_log`). Taking a baseline never touches the plan, so it
never reopens an approved plan.

**Drift** (`backend/app/baselines.py`) compares the stored baseline grid with the plan now, per week
or month, and attributes the change by **sequential substitution**: starting from the thawed baseline
inputs, drivers are switched to their current values in a fixed order (plan dates/hours → volume /
FTE demand → AHT/SUT → shrinkage (+ leave and training calendar) → occupancy & model settings (+ holidays)
→ deflection initiatives (+ channel-shift source rows) → roster → hiring classes (+ results, training/nesting settings) → attrition (+ tenure bands) → overtime →
other (+ hiring limits)), recalculating after
each. Step differences telescope, so driver effects sum exactly to the total change. A first
"passage of time" term = baseline inputs recalculated today − baseline as stored. Settings keys and
typed grid overrides are mapped to drivers; volume vs AHT uses upload rows matched on
date + interval. Read-only for every role that can read the plan.

**History** comes from `app.activity`: plan writes now store before/after values in the activity
payload (plan detail fields, typed grid cells old → new, roster and class row diffs, approval
from/to + note, baselines, hiring results old → new, shared scenarios). `audit_log` stays the
tamper-proof record (tenant admins only; it holds row counts, not cell values). The History API
renders entries in plain language; unless the caller has planner rights in the plan's business area,
roster identities are masked and only allowlisted roster fields (`access.ROSTER_SAFE_FIELDS`: the ones the
calculation uses, plus the tenant's extra visible columns) are shown. Colleague names are shown (product
decision), resolved from the stored user id with a "renamed" marker when needed; their e-mail only to planners.
Rows mentioning the personal what-if are never shown.

**PDF leadership pack** (`backend/app/pdf_pack.py`, ReportLab, pure Python): generated on the
server from the same RLS-scoped data; all data text is XML-escaped before ReportLab markup; no
employee personal details (ids, roster names, contact details); colleague names of the owner, approver
and note authors are shown, never an e-mail address; exporting writes an activity line but is not an edit.
### 6.7 Feeds, data quality and notifications (migration 010)

```mermaid
flowchart LR
  SRC[ACD / WFM / HR system] -->|POST /api/feeds/push/kind<br/>X-API-Key| API
  W[worker<br/>python -m app.worker] -->|HTTPS GET, no redirects,<br/>public IPs only| FILE[Source file<br/>CSV / JSON / XLSX]
  API & W -->|begin_request as key / feed identity| UP[Same upload endpoint<br/>validation + DQ gate]
  UP -->|RLS: planner in THAT BA| DB[(datasets, dq_results,<br/>feed_runs, audit_log)]
  API -->|app.notify: plan events| OUT[(notification_outbox)]
  W -->|alerts in each person's RLS context| OUT
  W -->|SMTP / Teams webhook, retries,<br/>quiet hours, digests| PEOPLE[People]
```

* **One load path.** A push or pull calls the very endpoint function a person's upload uses, inside a
  transaction opened with `app.begin_request` for a synthetic identity (`urn:cap-connect:api-key` /
  `urn:cap-connect:feed`, subject = key or feed id). Its roles are the least that allow the load:
  `capacity.planner@<BA>` per business area; `capacity.admin` only for organisation-wide kinds, which
  require a key scoped to all business areas. Validation, normalisation, the data-quality gate, the
  business-area write rule (API check and RLS) and the audit trail are therefore identical. The API also
  limits a key to its listed kinds and business areas.
* **Data-quality gate** (`app/dq.py`) runs before any write: blocking errors raise a 422 with row-level
  reasons and the request transaction commits only the `dq_results` row (`get_db` treats `DQBlocked`
  specially), so rejections stay on record; warnings save the data unchanged. `dq_results` is readable
  under the dataset rule (`can_read_dataset`) and, for tenant-wide files, only by readers of the business
  areas named in the file's rows (`business_areas`, migration 011; a personal file naming none: tenant
  admins). Messages never quote cells of personal files (headcount, shift schedule), quote at most a
  12-character sanitised snippet otherwise, and the latest non-clean result per dataset/scope becomes a
  `data_quality` alert whose text carries counts only. Duplicates are keyed on each file's real grain
  (weekly shrinkage / attrition: every identity column present; repeats there are warnings).
* **Run records.** `feed_runs` rows are written only by SECURITY DEFINER functions
  (`feed_run_begin/end`), which check the caller is a tenant admin or that run's own feed/key identity. A
  run opens, fetches, loads and closes in separate transactions, so a failed load still leaves a record.
* **Scheduling.** `app.worker_claim_feeds` leases due feeds with `FOR UPDATE SKIP LOCKED` (several workers
  are safe); the run end sets the next time from the cron expression or interval (UTC).
* **Notifications.** `app.notify()` (SECURITY DEFINER, needs a request context) chooses recipients from
  memberships (BA admins for a submission, owner + submitter for decisions, tenant admins for feed
  failures), skips service identities and the actor, requires every recipient to hold a role in the
  business area, applies their preferences, and names the actor only to recipients with planner rights
  there ("A colleague" otherwise). Alerts are computed by the worker per subscriber after
  `app.begin_worker_context(user)`, i.e. in that person's own RLS context with the memberships synced at
  their last sign-in, and de-duplicated by alert signature. Because roles are those of the last sign-in,
  nobody who has not signed in for `NOTIFY_MAX_IDLE_DAYS` (default 30; `app.can_receive_notifications`,
  migration 011) is a recipient, and delivery re-checks it (queued messages are skipped). Tenant admins can
  deactivate a person (`app.set_user_active`, audited): memberships, preferences (incl. Teams webhook) and
  queued messages are deleted and `begin_request` refuses their sign-in until reactivated. Queuing happens in a savepoint so it never
  fails the triggering action; delivery retries with exponential back-off (5 attempts), defers during quiet
  hours and folds digest messages into one per person per day.
* **Kept records.** Once an hour the worker calls `app.worker_delete_old_records` (migration 031, fixed periods, no
  argument): messages go after 90 days, feed and key runs and data-quality results after 12 months. The newest
  data-quality result per dataset/scope stays, and a sent alert leaves an empty mark for 12 months for the
  de-duplication.

## 7. Threat model (STRIDE summary)

| Threat | Example | Controls |
|---|---|---|
| Spoofing | forged/expired token, alg confusion, tenant hopping, a token issued for another app (confused deputy), a colleague posing under a chosen display name | JWKS + alg allow-list, iss/exp, `aud` required and verified (start-up refused without `OIDC_AUDIENCE`), begin_request tenant check, MFA; history stores user ids and marks names that differ from the identity provider's |
| Tampering | edit locked plan, move plan to another BA, forge audit rows | RLS WITH CHECK, guard triggers, append-only audit, column grants |
| Repudiation | "I didn't approve that", "my role was never changed" | activity feed + DB audit (user, DB role, before/after), approval entries carry the user id, membership audit rows only for real grants / role changes / revocations, request IDs |
| Information disclosure | cross-tenant/BA reads, PII to third parties or to viewers, verbose errors, secrets replayed to another host | RESTRICTIVE tenant RLS, BA policies (one case-insensitive BA rule), preview endpoints filtered like the GET routes, allow-list masking for viewers/recruiters, no e-mail as a colleague's name, local avatars, generic errors, feed secrets dropped when the feed's origin changes, no SMTP credentials without TLS |
| Denial of service | huge or chunked bodies, zip bombs, CPU-heavy spreadsheets, slow IdP, rotating `X-Forwarded-For`, wide plans | body/upload caps on the byte stream (API and web proxy), zip-bomb guard with per-part .xlsx limits, row/column/cell caps, staffing-calculator work budget and input bounds, container memory/process limits in compose, parsing and JWKS fetches off the event loop, rate limits per trusted client address and per user / API key, at most 2 calculations per caller and a bounded calculation queue, plan span cap, WAF (📋) |
| Elevation of privilege | viewer writes, planner approves own plan, app disables RLS | API + DB role checks, separation of duties, FORCE RLS, no BYPASSRLS |

### 7.1 Keys, credentials and outbound calls (feeds & notifications)

| Threat | Controls |
|---|---|
| Stolen API key | 256-bit random secret shown once; only SHA-256 stored, in a column the runtime role cannot SELECT; checked by `app.authenticate_api_key` (revoked/expired refused); scoped to kinds + business areas; revocable at once; `last_used_at` and run history per key; optional expiry; per-IP and per-key rate limits; every write audited as `API key: <name>` |
| Key used outside its scope | API check (kinds, business areas) **and** RLS through the key's derived roles (planner in its BAs only); organisation-wide kinds need an all-BA key |
| Feed credentials / Teams URL disclosure | AES-256-GCM with `CAPACITY_SECRETS_KEY` held only by API/worker (not in the DB, code or images); associated data binds each value to its purpose and tenant; never returned by the API, never logged (errors report only exception types), stripped from the audit log; feed URL query strings (pre-signed / SAS tokens) are encrypted the same way (`data_feeds.url_query_enc`, migration 011), the stored URL and the audit trail hold "…" placeholders only, and an edited redacted URL gets its stored values back **only while it points to the same origin** (scheme, host, port): when the origin changes, stored credentials and query values are dropped and must be re-entered (422 explains why), so they cannot be replayed to another host; rotation via `CAPACITY_SECRETS_KEY_OLD` and `scripts/rotate_secrets.py`, which re-encrypts every stored value under the new key so the old one can be retired (saving a feed or one's notification settings also re-encrypts). Audit rows written before migration 011 may still hold query values: rotate any SAS token saved earlier |
| SSRF via feed URL or webhook | https only; no user-info in URLs; DNS resolved once and private, loopback, link-local, reserved and IPv4-embedding IPv6 addresses (mapped, compatible, NAT64, 6to4/Teredo to private) refused; the connection is pinned to the validated address (TLS still verified for the host name), so DNS rebinding cannot move it; redirects refused; size and time limits; Teams webhooks limited to `TEAMS_ALLOWED_HOSTS`; fetched content is never echoed back beyond a short sanitised snippet in data-quality messages. With `HTTPS_PROXY` set the egress proxy resolves and connects (it must enforce the same deny list). `FEEDS_ALLOW_HTTP` / `FEEDS_ALLOW_PRIVATE_HOSTS` are development only |
| Malicious file content | same parser guards as uploads (UTF-8, row cap, zip-bomb guard), then the data-quality gate and normalisers |
| Information disclosure by messages | recipients must hold a role in the business area; alerts computed in the recipient's own RLS context; colleague names only to planners of that BA; data-quality alerts carry counts only; outbox readable by the recipient (and tenant admins, without bodies in the UI) |
| Mail credentials in clear text | `SMTP_TLS=none` is only for an unauthenticated local relay: with `SMTP_USERNAME`/`SMTP_PASSWORD` it is refused at start-up outside development, and the sender never logs in over an unencrypted connection |
| Access revoked in the identity provider | roles are synced at each sign-in, so a revoked role takes effect on the next request; push channels stop after `NOTIFY_MAX_IDLE_DAYS` without a sign-in, re-checked at delivery; tenant admins can deactivate a person at once (Admin › People & access). Residual: a role change for someone who keeps signing in elsewhere is only seen at their next sign-in here (next step: SCIM / IdP group check before delivery) |
| Abuse of worker functions | `worker_*`, `notify`, `begin_worker_context` are SECURITY DEFINER and callable by `capacity_app`: code running as `capacity_app` could act for another person or read pending messages. Same residual-risk class as `begin_request` (§5); mitigated by parameterised code only, review, and the audit trail. Next step: a separate worker DB role holding these grants |
| Feed identity with tenant-admin role | only organisation-wide feeds get it, and the identity is only ever used for that feed's load inside the worker/API code |

## 8. Configuration

API (`backend`):

| Variable | Purpose |
|---|---|
| `APP_ENV` | `production` (default) or `development` |
| `AUTH_DISABLED` | local only; refused unless `APP_ENV=development` |
| `OIDC_ISSUER`, `OIDC_AUDIENCE` (both required), `OIDC_JWKS_URL` | token validation |
| `OIDC_ROLES_CLAIM` / `OIDC_NAME_CLAIM` / `OIDC_EMAIL_CLAIM` | claim names (defaults: roles, name, email) |
| `OIDC_TENANT_CLAIM` or `TENANT_KEY` | tenant from a token claim (multi-tenant) or a fixed key |
| `DATABASE_URL` | `capacity_app` DSN (use `sslmode=verify-full` in production) |
| `ALLOWED_HOSTS` | must include the host the Next.js server uses to reach the API |
| `MAX_UPLOAD_BYTES`, `MAX_BODY_BYTES`, `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_USER_PER_MINUTE`, `INFLIGHT_PER_USER` (4), `INFLIGHT_PER_TENANT` (`DB_POOL_MAX` ÷ 2, never more), `HEAVY_READ_CONCURRENCY` (2), `DB_POOL_MAX`, `DB_QUERY_SECONDS` (30, one database statement; [spec 0014](specs/0014-database-time-limit.md)) | limits (in-flight: requests in progress at once, checked at sign-in) |
| `CALC_CACHE_MB` (256), `CALC_CONCURRENCY` (2), `CALC_WAIT_SECONDS` (10), `CALC_PER_CALLER` (2), `CALC_QUEUE` (4 × concurrency) | calculation cache size in MB; calculations run at once; how long a request waits for a slot before a 503 "busy, retry"; calculations one person or API key may have running or waiting (429 beyond); requests that may wait for a slot (503 at once beyond). A freed slot goes to the tenant, then caller, with the fewest running, then the tenant served least recently |
| `FORWARDED_ALLOW_IPS` (uvicorn) | the web tier's address; only its `X-Forwarded-For` is trusted |

Pages over many plans (alert bell, Operational Dashboard, roll-ups, Hiring Cadence, optimiser) read Settings, holidays and
other shared uploads once per request (`Db.memory()`), and every plan's grid tables in one statement (`read_ahead`). The memory
belongs to one request and one user, and is dropped as soon as the request writes or locks anything.

Feeds & notifications (API and worker): `CAPACITY_SECRETS_KEY`, `CAPACITY_SECRETS_KEY_OLD`, `APP_BASE_URL`,
`SMTP_*`, `TEAMS_ALLOWED_HOSTS`, `WORKER_POLL_SECONDS`, `NOTIFY_ALERTS_EVERY_MINUTES`, `NOTIFY_MAX_IDLE_DAYS`, `FEEDS_MAX_BYTES`,
`FEEDS_TIMEOUT_SECONDS`, `FEEDS_TOTAL_SECONDS`, `FEEDS_WORKERS` (see README). Feed pulls, scheduled or "Run now", run only in the worker, on their own threads, at most one per tenant (`app.worker_claim_feeds`, migration 022), each bounded by `FEEDS_TOTAL_SECONDS`; no API request waits on another server. The worker (`python -m app.worker`) needs `DATABASE_URL`, and the feed and
notification settings above for the features it runs (it decrypts feed credentials and sends messages). In a pilot
(`docker-compose.pilot.yml`) both services get these, with `APP_BASE_URL` set to `https://$CAP_HOST`.

Web (`frontend`): `BACKEND_URL`, `TRUSTED_PROXY_HOPS` (default 1) and `MAX_BODY_BYTES` (runtime), and at build time `NEXT_PUBLIC_OIDC_AUTHORITY`,
`NEXT_PUBLIC_OIDC_CLIENT_ID`, `NEXT_PUBLIC_OIDC_SCOPE`, `NEXT_PUBLIC_ORG_NAME`, `NEXT_PUBLIC_ORG_LOGO` (`frontend/lib/brand.ts`).

Database: run `python -m scripts.init_db` with an admin DSN on install and again after every upgrade
(creates roles, database, schema, tenant; applies pending migrations idempotently). Set the `capacity_app` password from a secrets manager, or use IAM/Entra DB auth.

## 9. Roadmap / next enhancements

1. ~~UI enhancements~~ done: summary charts, grain switch, roll-ups, plan-type badges, dark mode, responsive layout, accessibility.
2. ~~Queue/backlog modelling for back office ("FTE Required @ Queue", TAT model)~~ done.
3. Signed request context in the database (closes the residual risk in §5).
4. Admin screens: membership overview, audit-log viewer, tenant settings.
5. Platform controls marked 📋 (IaC for WAF, private networking, KMS, backups, SIEM).
