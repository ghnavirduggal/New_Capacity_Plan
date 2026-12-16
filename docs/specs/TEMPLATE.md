# NNNN: Feature name

Status: Draft
<!-- Draft → Agreed (product owner has approved Rules and Edge cases) → Built (merged) -->
Owner:
Pull requests:

## Purpose

What problem this solves and for whom, in two or three sentences. What does the user decide
or do differently because of it?

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | | | |
| planner | | | |
| admin | | | |
| API key | | | |

## Inputs

Every value the feature reads, typed or uploaded or stored, with its unit and allowed range.
Ranges for settings go in `GENERAL_SETTING_RULES`. The form reads them from the API.

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| | | | | |

## Rules

The calculation or behaviour, written so that someone could work an example by hand. Say the
grain (interval, day, week, month), and for each figure whether it is a **count** (sums over
time), a **level** (stays the same over time) or a **rate**. Include one worked example with real
numbers.

## Edge cases

Answer every row that applies. Delete none: mark `n/a` with a reason. Each answered row names
the test that proves it.

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | **Weeks that straddle a month.** What does a month total include? Does a month edit read back exactly what was typed? Does it leave untyped neighbouring months alone? (RB6-4, RB6-5) | | |
| E2 | **Day grain.** Are non-working days treated the same on the supply side and the requirement side? (RB6-3) | | |
| E3 | **Per-period settings.** Is shrinkage, occupancy or working days read for each period, not taken from the first one? (RB6-1, RB6-11) | | |
| E4 | **Count, level or rate.** For each figure, what does a month or week edit do: sum, repeat, or average? (RB6-9) | | |
| E5 | **Plans that start in the future, and training or nesting periods.** Is anything applied too early, such as attrition during training? (RB6-7) | | |
| E6 | **Rounding.** Is the calculation done on unrounded values, with rounding only for display? (RB6-12) | | |
| E7 | **Comparisons.** Are both sides on the same basis (same unit, same plan, same period)? Is the wording right when they are equal? (RB6-8, RB6-2) | | |
| E8 | **Scope names.** Is everything matched through `app.scope`, so that case and spaces don't matter, never by substring? Does a write reuse the stored spelling? (RB6-6, RB7-2, RC7-5) | | |
| E8b | **Whose data.** Does the feature use only the plan's own business area's uploaded data, never another business area's or organisation-wide "All" rows (`row_in_scope`)? What does it show when there is none? (RB7-1) | | |
| E9 | **Totals across plans.** Does it use plans of record only (`store.plans_of_record`)? If drafts are included on purpose, is that marked `# guard: active plans`? (RB6-10) | | |
| E10 | **Inherited settings.** Does saving at one level (global, location, team) pin values for other levels? Can a user go back to "inherited"? (RC6-1) | | |
| E11 | **Bad input.** Is every body field tested with the wrong type, null, missing, a very long string and a control character? The fuzzer must see a 4xx, never a 500. (RC6-8, RC6-5) | | |
| E12 | **Big input.** What are the row, cell, size and time caps? Are uploads over a cap refused with a reason, never truncated? (RA6-1, RC6-2) | | |
| E13 | **Expensive work.** Can one user, or one key, starve everyone else? What are the per-caller limit and the queue limit? (RA6-3) | | |
| E13b | **Work before sign-in.** Does anything costly (reading or parsing a body, a file, a calculation) happen before the caller is signed in? Is the cost bounded by structure, not only bytes? (RA7-5) | | |
| E14 | **Who said it.** Are author and time stamped by the server? Is history append-only? (RA6-2) | | |
| E15 | **Personal data.** Which columns can viewers see? Is the refusal list tokenised, not exact-match? (RA6-4) | | |
| E16 | **Exports.** Are CSV files written through `lib/csv.ts` `toCsv`? Are control characters removed from Excel cells? (RA6-5, RA6-7) | | |
| E17 | **Access over time.** What happens when a user is deactivated, a role changes or a key expires? (RA6-6) | | |
| E18 | **Words match behaviour.** Do the Help text, labels and PDF wording all say what the code does? (RC6-4, RB6-5) | | |
| E19 | **Accessibility.** Is contrast at least 4.5:1 in light and dark mode? Can everything be reached by keyboard, and does focus return when a dialog closes? Does it work at 390 px wide? (RC6-3, RC6-6) | | |
| E20 | **Safe defaults.** Are the shipped settings and documentation safe to deploy as they are? (RA6-8, RC6-7) | | |

Add rows for edges that are specific to this feature.

## Shared rules used

Tick each one the feature touches. If a rule doesn't fit, say why, and get it agreed before
building.

- [ ] Scope matching: `app.scope`
- [ ] Plan of record: `store.plans_of_record`
- [ ] Settings ranges: `GENERAL_SETTING_RULES`, read by the form from `/api/forecast/settings/rules`
- [ ] CSV export: `frontend/lib/csv.ts`
- [ ] Uploads: `fileparse.parse_upload` (caps and slots)
- [ ] Heavy calculations: the calc gate in `cache` (per-caller limit and queue)

## Out of scope

What this feature deliberately does not do, so reviewers do not report it as missing.

## Review

Filled in by the reviewer against the merged code and the running app.

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | | |
| E1–E20: each answered row holds | | |
| Behaviour not described in the spec | | |
| Help text checked | | |
