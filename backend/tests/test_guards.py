"""Guards that keep fixed bug classes fixed. Each review round found the same kinds of bug
in new places; these fail the build when new code reintroduces one, and say which shared
helper to use instead.

* Scope names are compared through app.scope (name_key / same_name / scope_norm /
  rows_by_scope), never with ad-hoc .lower() / .strip().lower() (RB6-6, RB5, R1).
* Totals use the plan of record: SQL that includes Save-As alternatives ('draft') must be
  marked "# guard: active plans" (RB6-10).
* Settings and holidays are read through the loader (rows_by_scope), not ds_get with an
  exact key, outside the save/list endpoints listed here.
* Every Settings form field the page range-checks has a rule in the API's table, so the
  form and the API agree (RC6-5).
"""

from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
ROOT = APP.parents[1]


def _lines(skip: set[str] = frozenset()):
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel in skip:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            yield rel, n, line


def test_scope_names_are_compared_through_app_scope():
    pattern = re.compile(r"(business_area|sub_business_area|\[\"ba\"\]|\[\"sba\"\]|\[\"site\"\]|\[\"location\"\]|scope_key|scope_ba)"
                         r"[^#]*\.(lower|casefold)\(\)")
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in _lines({"scope.py"}) if pattern.search(line)]
    assert not bad, "Compare scope names with app.scope.name_key / same_name / scope_norm:\n" + "\n".join(bad)


def test_sql_including_alternatives_is_marked():
    pattern = re.compile(r"\('current',\s*'draft'\)|\('draft',\s*'current'\)")
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in _lines() if pattern.search(line) and "guard: active plans" not in line]
    assert not bad, ("Totals use the plan of record (store.plans_of_record). If a query must include Save-As "
                     "alternatives, mark the line '# guard: active plans':\n" + "\n".join(bad))


def test_settings_and_holidays_are_read_through_scope_matching():
    allowed = {"routers/data.py", "routers/planning.py", "calc/loader.py"}   # save, list and version endpoints
    pattern = re.compile(r"ds_get\(db, \"(settings|holidays)\"")
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in _lines() if pattern.search(line) and f not in allowed]
    assert not bad, "Read settings/holidays with calc.loader (rows_by_scope matches scope keys):\n" + "\n".join(bad)


def test_every_range_checked_settings_field_has_an_api_rule():
    from app.calc.engine import GENERAL_SETTING_RULES, QUEUE_SETTING_KEYS

    src = (ROOT / "frontend" / "app" / "settings" / "settings-client.tsx").read_text()
    block = src[src.index("const FIELD_SETTING"):]
    block = block[:block.index("};")]
    keys = re.findall(r':\s*"([a-z_]+)"', block)
    assert keys, "FIELD_SETTING map not found"
    missing = [k for k in keys if k not in GENERAL_SETTING_RULES and k not in QUEUE_SETTING_KEYS]
    assert not missing, f"Settings fields without a rule in GENERAL_SETTING_RULES: {missing}"
