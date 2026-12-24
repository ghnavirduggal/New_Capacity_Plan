# 0002: Every uploaded row names its business area

Status: Built
<!-- Written after the fact (review RE12-4a, decision 19): #131 shipped without a spec and round 12
     found four follow-ups (RA12-1/5/8/9, RC12-4/9), fixed in the business-area rule PR. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #131 (rule), #136 (one rule module, round 12)

## Purpose

Organisation-wide files (headcount, shift schedule, leavers, shrinkage, new-hire classes) are read
by every business area. A row with no business area was shown to everyone and used by no plan,
and a row naming two areas was shown to one and counted in the other. Every row must name exactly
one business area, read the same way by the upload check, the read filter and storage.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | rows of the business areas they can read (personal columns masked) | nothing | RLS on `app.datasets` and `access.visible_rows` |
| planner | rows of their business areas | uploads for their business areas | a row naming another area is refused |
| admin | all rows; "missing business area" report | uploads; fixing older rows | tenant admins only for untagged rows |
| API key | n/a | uploads of its kinds for its business areas | same rule as a manual upload |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Business-area column | each row of an upload | text | one non-blank value naming a business area; header in any spelling (`header_key`: case, punctuation and invisible characters ignored) | the upload is refused (422) with spreadsheet row numbers |
| Field list per kind | `scope.BA_FIELDS[kind]` | header names | e.g. headcount: Business Area, Journey; new hire: Business Area, Program | n/a (code) |
| "Level 3" | headcount | text | read as the sub-area, never as the business area (decision 10) | n/a |
| Attrition scope | scope of a weekly/raw attrition save or feed | key | must name its business area when it names a sub-area, channel or site (decision 11) | 422 |

## Rules

- One reader, `scope.ba_of(row, BA_FIELDS[kind])`, returns `(value, conflict)`. The upload check
  (`dq.business_area_issues`), the read filter (`access.row_ba` / `visible_rows`), the
  normalisers and the admin report all use it.
- A row naming two different business areas is refused at upload (decision 10). A stored row
  that does (older data) is readable only by readers of every area, and its data-quality result
  is for tenant admins.
- Messages number rows as the spreadsheet does: the header is row 1, the first data row is row 2
  (`scope.numbered_rows`, decision 12).
- Rows sent back unchanged in an edit (`kept`) are not re-checked, so older untagged rows don't
  block every Weekly table save.
- Worked example: a headcount file with header `Business-Area` and rows `Retail`, ``, `Cards`
  is refused with "1 row(s) name no business area (row 3)". The same file with `Cards` in row 3
  saves, and a Retail-only viewer reads row 2 only.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1–E7 | Calculation edges | n/a: the rule is about who reads a row, not about a figure | — |
| E8 | Scope names | business areas are matched with `scope.name_key`; headers with `header_key` | `test_business_area_required.py` (8 header spellings) |
| E8b | Whose data | a row is used only by plans of the area it names | `test_one_business_area_rule` (guard) |
| E9, E10 | Totals, inherited settings | n/a | — |
| E11 | Bad input | blank, whitespace-only, two areas and "All"-style values are refused, never a 500 | `test_business_area_required.py` |
| E12 | Big input | the existing upload caps apply; the check is linear in rows | `test_dq.py` |
| E13, E13b, E14 | Expensive work, auth, authorship | n/a: unchanged | — |
| E15 | Personal data | masking is unchanged; the check message names rows, never personal values | `test_dq.py` |
| E16, E17 | Exports, access over time | n/a | — |
| E18 | Words match behaviour | Help and the Data uploads warning say "every row needs its business area" with spreadsheet row numbers | `test-ux.mjs` (RC12-4/9) |
| E19 | Accessibility | the warning is text above the grid, not colour only | `test-ux.mjs` |
| E20 | Safe defaults | the templates name the caller's first business area (decision 16) | `test_business_area_required.py` |

## Shared rules used

- [x] Scope matching: `app.scope`
- [ ] Plan of record: `store.plans_of_record` (n/a)
- [ ] Settings ranges (n/a)
- [ ] CSV export (n/a)
- [x] Uploads: `fileparse.parse_upload` (caps and slots)
- [ ] Heavy calculations (n/a)

## Out of scope

Migrating older untagged rows automatically: tenant admins fix them from the missing-area report.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app, 24 Dec 2026: the blank row is refused with "row 3" (API and Data uploads page); the corrected file saves, and a Retail-only viewer reads one row |
| E1–E20: each answered row holds | Pass | Running app: blank, "All", `*` and two areas refused; attrition without an area refused; an API key gets the same rule; the missing-area report is for administrators; the template names the caller's area; the tests named above pass |
| Behaviour not described in the spec | None found |  |
| Help text checked | Pass | The data-quality topic: every row needs its business area, rows numbered as in the spreadsheet |
