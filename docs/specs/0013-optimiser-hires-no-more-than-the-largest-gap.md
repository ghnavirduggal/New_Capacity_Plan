# 0013: The optimiser hires no more people than the largest gap

Status: Built
Owner: product owner
Pull requests: #154

## Purpose

A trainee in nesting or ramp-up gives only part of a person. To fill those weeks the business-area optimiser hired extra
people: for a gap of 4 FTE it recommended 7 starters, which left the team 3 over once everyone was up to speed. The product
owner agreed in December 2026 that it should stop at the largest gap.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | nothing: costs are for planners and admins | nothing | their business areas |
| planner | the result | applies it to a plan | their business areas |
| admin | the result | applies it | none |
| API key | as its role | as its role | as its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Gap | the plan: coverage target × required − supply, from this week on | FTE per week | 0 or more | no gap, no hiring |
| FTE a starter gives | training and nesting pass rates, nesting productivity, ramp-up, attrition | FTE per week | 0 to 1 | as in the plan |
| Class size | Settings › Hiring limits | people | as in Settings | no minimum; at most 1,000 |

## Rules

1. **Largest gap** (level) = the largest weekly gap among the weeks a new class can still help.
2. **Limit.** In every week, the FTE that all recommended new hires give together stays less than one person above the
   largest gap. So the last person is rounded up, as in Excel's ROUNDUP, and drop-outs are allowed for.
3. **Leavers.** A later class may replace them. Nobody is hired early to make up for people who leave later.
4. **Minimum class size.** A class cannot be smaller, so the smallest classes that hold the people needed are allowed.
5. **What stays short** goes to overtime, agency or lending, or is reported as unmet with the reason "new hires limited to
   the largest gap". The limit holds with "Must cover where possible" and with a price for unmet FTE-weeks.

Worked example: 4 FTE short every week. A starter gives 0.6 in the nesting week and 1.0 after it. Before: 4 ÷ 0.6 = 6.67,
so 7 starters, and 7 − 4 = 3 over from the next week on. Now: 4 starters. The nesting week has 4 × 0.6 = 2.4 and stays 1.6
short; every later week is covered. If one in ten drops out, 4 ÷ 0.9 = 4.44, so 5 starters.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1, E2, E4 | Months, days, counts and levels | n/a: weekly levels, as before | — |
| E3 | Per-period settings | what a starter gives is read for each week | `test_coefficients_match_the_hiring_solver` |
| E5 | Training and nesting | a gap that no class can reach does not raise the limit | `test_a_gap_no_class_can_reach_does_not_raise_the_limit` |
| E6 | Rounding | up to a whole starter, on unrounded gaps | `test_nobody_is_hired_only_to_fill_nesting_weeks` |
| E7 | Comparisons | plan by plan keeps its own hiring solve; when it covers more, the page says "Not comparable" and by how much | `test_comparison_is_like_for_like` |
| E8, E8b | Names and whose data | n/a: unchanged | — |
| E9 | Totals across plans | the limit is per plan | `test_site_trainer_capacity_binds_across_plans` |
| E10 | Inherited settings | n/a: no new setting | — |
| E11, E12, E13, E13b | Bad or big input, expensive work, sign-in | n/a: unchanged; the time limit still holds | `test_solves_a_business_area_of_ten_plans_quickly` |
| E14 to E17 | Author, personal data, exports, access | n/a: unchanged | — |
| E18 | Words match behaviour | Help says the limit and the reason | — |
| E19, E20 | Accessibility, defaults | n/a: no new control | — |
| E21 | Minimum class size above the gap | one smallest class is allowed | `test_class_size_and_gap_limits`, `test_nobody_is_hired_only_to_fill_nesting_weeks` |
| E22 | Leavers | a later class replaces them | `test_starters_never_pass_the_largest_gap_to_offset_later_leavers` |

## Shared rules used

- [ ] Scope matching: n/a
- [ ] Plan of record: unchanged
- [ ] Settings ranges: n/a
- [ ] CSV export: n/a
- [ ] Uploads: n/a
- [x] Heavy calculations: unchanged

## Out of scope

The hiring solver on a single plan and close-the-gap, which size classes their own way.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: need 10, 6 in the team; 4 starters (7 before); supply 8.6 in the nesting week with overtime, then 10.0 to the end of the plan |
| E1–E20: each answered row holds | Pass | the tests named above; every optimiser test also runs an independent check of the limit |
| Behaviour not described in the spec | None | |
| Help text checked | Pass | Business-Area Cost Optimiser |
