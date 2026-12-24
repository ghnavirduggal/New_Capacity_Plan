# 0003: Reading roster roles and the tenant's Role mapping

Status: Built
<!-- Written after the fact (review RE12-4a, decision 19): #122 shipped without a spec and round 12
     found follow-ups (RB12-2/3/4), fixed in the roles PR. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #122 (role rule and mapping setting), #138 (round 12)

## Purpose

A roster's role decides who is production supply. Roles were matched by substring ("Settlements
Agent" read as a team leader). Roles are read by whole words, a tenant can map its own role
names, and every reader uses the same mapping at the same date.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the plan's results | nothing | n/a |
| planner | the roster save warning | the roster | their business areas |
| admin | Settings › Role mapping | the mapping (a versioned setting) | per settings scope |
| API key | n/a | n/a | n/a |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| role / position / job_role | roster row | text | any | blank reads as agent |
| role_mapping | Settings (versioned) | {role name: class} | at most 200 roles of at most 80 characters, in English letters (spec 0005; a stored one in other letters stays); class agent, sme, team_leader or support | refused by `validate_role_mapping` |

## Rules

- Classes: team leader (team leader, team lead, teamleader, TL, supervisor), SME (SME, subject
  matter expert), support (trainer, QA, quality, HR, WFM, workforce management, real time
  analyst, RTA, AVP, VP, vice president, director), anything else agent. Plurals read as the
  singular. The tenant's mapping wins (decision 4).
- The mapping is read at the later of today and the plan's first day, by every reader: the
  engine, the baseline summary, the roster save warning and the tenure suggestion
  (`roles.mapping_at`, decision 3).
- Supply, Actual Attrition and Actual New Hire HC count agents and SMEs only. A leaver who left
  before their production start is a training loss, not attrition (decision 2).
- Saving a roster lists roles read as team leaders or support, and, when there is more than one
  agent role value, the values read as agents.
- Worked example: 10 Agents, 1 Team Leader and 1 QA who leave in week 2: Actual Attrition HC 0
  and 0 % (TL and QA are not in the headcount it is divided by).

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1–E4, E6, E7 | Month and grain edges | n/a: roles are per person, not per period | — |
| E5 | Future plans and training | a training drop-out is not attrition; a plan starting later reads the mapping at its first day | `test_round12_roles.py` |
| E8 | Scope names | role names compared by their words | `test_roles.py` |
| E8b–E10 | Whose data, totals, inherited settings | the mapping is a versioned setting inherited like the others | `test_round12_roles.py` |
| E11 | Bad input | an invalid mapping is refused with a reason | `test_roles.py::test_role_mapping_setting_is_validated` |
| E12–E17 | Caps, auth, exports, access | n/a: unchanged | — |
| E18 | Words match behaviour | Help lists the words, plurals, the mapping date and the attrition rule | Help text |
| E19 | Accessibility | n/a (text warning) | — |
| E20 | Safe defaults | ambiguous roles (Coach, Workforce Planner) stay agents unless mapped | `test_round12_roles.py` |

## Shared rules used

- [ ] Scope matching (n/a)
- [ ] Plan of record (n/a)
- [x] Settings ranges: `validate_role_mapping` in the settings rules
- [ ] CSV export (n/a)
- [ ] Uploads (n/a)
- [ ] Heavy calculations (n/a)

## Out of scope

Role changes over time for one person (one class per roster row; spec 0006 adds temporary promotions); per-day classification.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: 10 Agents, a Team Leader and a QA who leave: Actual Attrition HC 0 and 0 %; an agent who leaves counts 1 |
| E1–E20: each answered row holds | Pass | Running app: plurals, SME, Coach and "Settlements Agent"; a mapping dated this week reaches a running plan; an invalid mapping is refused; a training drop-out is no attrition; both roster warnings; a viewer cannot save; the tests named above pass |
| Behaviour not described in the spec | None found |  |
| Help text checked | Pass | Role words, plurals, mapping date and attrition rule |
