# 0001: Settings ranges

Status: Built
Owner: planning team
Pull requests: #57 (API checks), #58 (inherit and partial saves), #64 (form reads the API's ranges)

> A worked example of the template, written after the fact from rounds 5 and 6. Use it as a
> model for how much detail a spec needs.

## Purpose

Planners set shrinkage, service level, attrition and about 50 other values at global,
location or team level, and every plan's figures depend on them. A value typed in the wrong
unit (150 instead of 0.15), or out of range, used to be saved and shown in plans as
nonsense. Saves must now refuse such values with a plain reason, and the page and the API
must apply the same limits.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | Every settings page, and where each value comes from | Nothing | Only their business area, when scoped |
| planner | Same as viewer | Saves and deletes versions | Only their business area, when scoped |
| admin | Everything | Everything | Their tenant |
| API key | As its role | As its role | As its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Fractions (shrinkage, service level, occupancy, utilisation, rates) | Settings form, `POST /api/forecast/settings` | fraction; the form shows % | `GENERAL_SETTING_RULES` per key: for example shrinkage 0–0.99; target SL above 0 and below 1 | 422 with "must be a fraction…". The form refuses before sending |
| Interval minutes | same | minutes | 5, 10, 15, 30 or 60 | 422 "must be one of …" |
| Planned attrition | same | % a year | 0–500 (leavers are replaced, so a year can exceed 100%; 500% is about 9.6% a week). 0 = no leavers; blank = the uploaded attrition history | 422 |
| Productivity and AHT curves | same | % per week | up to 52 numbers within `CURVE_RULES` | 422 |
| Any key left empty | same | | `null` clears the key and the value is inherited again | "" is refused |

## Rules

1. `engine.GENERAL_SETTING_RULES` is the only range table. `validate_general_settings` checks a
   save after it is merged with the stored version, so a partial save can't leave an invalid
   whole.
2. `GET /api/forecast/settings/rules` serves the same table. Fraction kinds are shown ×100 on the
   form. Exclusive bounds are marked `min_exclusive` and `max_exclusive`.
3. A save sends only the fields the user changed, with their group. Every other value stays
   inherited from the level above.
4. **Example.** A team saves shrinkage 35%. The form sends `0.35`, the API stores `0.35`, and the
   team's plans use 35%. Typing 150% gives "Shrinkage must be at most 99%" and sends nothing.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1–E7 | Calculation edges | n/a: this feature stores inputs; the calculations are specified elsewhere | |
| E8 | Scope names | Location and team keys are matched through `rows_by_scope` | `test_scope.py::test_location_settings_match_case_insensitively` |
| E9 | Totals across plans | n/a | |
| E10 | Inherited settings | Only changed fields are sent. "Use inherited" sends `null` | `test_settings_inherit.py::test_use_inherited_clears_the_team_value`; test-ux "Settings saves send only what changed" |
| E11 | Bad input | Wrong type, `NaN`, `inf`, booleans and strings give a 422 with a reason | `test_settings_validation.py`; `test_api_fuzz.py` |
| E12–E17 | Uploads, load, authorship, personal data, exports, access over time | n/a: no uploads or exports. Saves are versioned, with author and date stamped by the server | |
| E18 | Words match behaviour | Form messages are built from the API's `what` text | test-ux "Settings bounds come from the API rule table" |
| E19 | Accessibility | Errors appear in a live region; inputs carry min and max | a11y CI job |
| E20 | Safe defaults | The shipped defaults are inside every range | `test_settings_validation.py::test_sensible_settings_pass` |
| F1 | A form field has no API rule | The build fails | `test_guards.py::test_every_range_checked_settings_field_has_an_api_rule` |

## Shared rules used

- [x] Scope matching: `app.scope`
- [ ] Plan of record: `store.plans_of_record` (not needed: no totals)
- [x] Settings ranges: `GENERAL_SETTING_RULES`, read by the form from `/api/forecast/settings/rules`
- [ ] CSV export: `frontend/lib/csv.ts` (not needed: no exports)
- [ ] Uploads: `fileparse.parse_upload` (not needed: no uploads)
- [ ] Heavy calculations: the calc gate in `cache` (not needed: no heavy calculations)

## Out of scope

Queue sizing settings (`QUEUE_SETTING_KEYS`) have their own validation and are not covered
here. Holidays are an upload.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Interval 45 refused in the running app with no POST sent (PR #64) |
| E1–E20: each answered row holds | Pass | Tests listed above. CI is green on #64 |
| Behaviour not described in the spec | None found | |
| Help text checked | Pass | |
