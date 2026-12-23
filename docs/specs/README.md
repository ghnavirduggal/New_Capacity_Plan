# Feature specs

Six review rounds kept finding the same kinds of bug: a month edit that reads back a different
number, a total that counts draft copies, a name that only matches in one case, a field that
500s on the wrong type. Most were not coding slips. Nobody had written down what the feature
should do at the edges, so the code, the Help text and the reviewer each guessed.

A spec is one page that settles those questions **before** the code is written. Reviews then
check the code against it instead of hunting for surprises.

## When a spec is needed

| Needs a spec | No spec |
|---|---|
| A new page, endpoint, upload or export | Copy and label fixes |
| A new or changed calculation (a formula, a grain, a roll-up) | Dependency bumps |
| A new setting, alert or permission | A bug fix that restores what an existing spec says |
| Anything that combines numbers across plans or scopes | Styling that changes no behaviour |

When unsure, write the spec: a small feature gets a small spec.

## Steps

1. **Write.** Copy [`TEMPLATE.md`](TEMPLATE.md) to `NNNN-short-name.md` (next free number). Fill in
   every section. Write `n/a` and say why rather than deleting a section.
2. **Agree.** The product owner reads **Rules** and **Edge cases** and changes them until they are
   right. Set `Status: Agreed`. Code starts here, not before.
3. **Tests first.** Each edge-case row names the test that covers it. Write those tests, and see
   them fail.
4. **Build.** Use the shared rules (ARCHITECTURE "Shared rules"). `tests/test_guards.py` fails the
   build if you go around them.
5. **Review against the spec.** The reviewer checks every rule and edge-case row against the code
   and the running app, and fills in the **Review** table. Anything the code does that the spec
   does not say is a finding, even when it looks right.
6. **Ship.** The pull request links the spec. Set `Status: Built`.

## When a bug gets through anyway

Ask which spec question would have caught it. If the answer is "none", add that question to the
**Edge cases** checklist in `TEMPLATE.md`. That way the next feature has to answer it. The
checklist is the project's memory of what went wrong. Every item in it today came from a review
finding (the IDs are in brackets).

`backend/tests/test_specs.py` checks that every spec has the required sections and a valid
status.

The pull-request template lists the four "needs a spec" cases as a checklist, and the
`spec-check` workflow fails a pull request whose description has no Spec section that links a
spec or says why none is needed (review RE12-4a). 0002 and 0003 were written after the fact for
#131 and #122, the two features whose missing specs led to round-12 follow-ups.
