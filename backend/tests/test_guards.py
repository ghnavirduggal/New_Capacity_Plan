"""Guards that keep fixed bug classes fixed. Each review round found the same kinds of bug
in new places; these fail the build when new code reintroduces one, and say which shared
helper to use instead.

* Scope names are compared through app.scope (name_key / same_name / scope_norm /
  rows_by_scope), never with ad-hoc .lower() / .strip().lower() (RB6-6, RB5, R1, RC7-5),
  and never by substring ("Retail" in "Retail Banking", RB7-2).
* Data uploaded for a business area is used only by that business area's plans (product
  rule, RB7-1): calculations read tenant-wide uploads only through a scope filter
  (app.scope.row_in_scope) and mark the read "# guard: scope-filtered".
* Totals use the plan of record: SQL that includes Save-As alternatives ('draft') must be
  marked "# guard: active plans" (RB6-10).
* Settings and holidays are read through the loader (rows_by_scope), not ds_get with an
  exact key, outside the save/list endpoints listed here.
* Every Settings form field the page range-checks has a rule in the API's table, so the
  form and the API agree (RC6-5).
* A loop that skips a "broken" plan does not skip a busy server: Busy / TooMany are re-raised,
  never swallowed by "except Exception" (RC7-4: the bell said "no alerts").
* Forward-looking numbers count the current period and later (calc.periods.forward_start,
  RB7-10/11): a portfolio() call either starts there or is marked "# guard: whole span".
  Shortfall headlines (weeks / periods short, peak hiring need or shortfall, worst gap, top
  shortfalls) are computed with calc.periods.shortfall_stats / forward_* nearby, or marked
  "# guard: forward (...)" / "# guard: whole span (...)": RB8-4/5/7/9 and BB8-1 found five
  screens #75's call-level guard could not see.
* Interval rows are sized at their data's own spacing through engine.interval_length (RB7-14,
  RB8-1); a Settings interval length is read directly only where there are no interval rows
  ("# guard: notional interval").
* Every demand row is read at its own grain, channel by channel (RB8-6): no dataset-wide grain
  taken from the first row (rows[0]["_grain"]) unless marked "# guard: one upload".
* JSON from outside (request bodies, pushed or fetched files) is parsed only by app.api_route
  (decode_json / read_json): value budget, depth and large-body slots (RA8-2, RA8-3, RA8-7).
  Other json.loads calls read stored data and are marked "# guard: not request data".
* A request's transaction commits before its response is sent: get_db is always used with
  scope="function" (RC8-6). With FastAPI's default request scope the commit ran after the
  200, so a failed commit still told the client "saved".
* Columns a tenant admin makes visible to viewers are judged by ONE allow-list rule,
  access.admin_column_allowed, at save and at read (RA8-4: the deny-list grew every round).
  Nothing outside access.py calls the personal-word checks directly.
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
    # Any .lower()/.casefold() on a line that handles a scope name: a field name, or a variable
    # conventionally holding one (ba, sba, site, location, channel, program, lob, row_ba ...).
    pattern = re.compile(r"(business_area|sub_business_area|\[\"ba\"\]|\[\"sba\"\]|\[\"site\"\]|\[\"location\"\]|scope_key|scope_ba"
                         r"|\b(ba|sba|site|location|channel|program|journey|lob|row_ba|sel_ba|named)\b|business area|Business Area)"
                         r"[^#]*\.(lower|casefold)\(\)")
    helper = re.compile(r"lambda \w+: [^#]*\.(lower|casefold)\(\)")   # low = lambda v: ...lower() (RC7-5)
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in _lines({"scope.py"}) if (pattern.search(line) or helper.search(line))
           and "scope_type" not in line and "guard: not a scope name" not in line]
    assert not bad, "Compare scope names with app.scope.name_key / same_name / scope_norm:\n" + "\n".join(bad)


def test_scope_names_are_not_matched_by_substring():
    pattern = re.compile(r"\b\w+\)? (not )?in (ba|sba|site|name_key\()(?!\w)")
    loop = re.compile(r"\bfor \w+ in (ba|sba|site)\b")
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in _lines({"scope.py"})
           if pattern.search(line) and not loop.search(line)]
    assert not bad, ("A name contained in another is a different business area (RB7-2: 'Retail' is not "
                     "'Retail Banking'). Compare whole names with app.scope.same_name / row_in_scope:\n" + "\n".join(bad))


UPLOAD_KINDS = ("attrition_weekly", "attrition_raw", "shrinkage_weekly", "roster_long", "roster_wide", "new_hire")


def test_calculations_read_tenant_wide_uploads_through_a_scope_filter():
    pattern = re.compile(r"ds_get(_obj)?\(db, \"(" + "|".join(UPLOAD_KINDS) + r")\", \"global\"\)")
    calc = [(f, n, line) for f, n, line in _lines() if f.startswith("calc/")]
    bad = [f"{f}:{n}: {line.strip()[:120]}" for f, n, line in calc
           if pattern.search(line) and "guard: scope-filtered" not in line]
    assert not bad, ("Data uploaded for a business area is used only by that business area's plans (RB7-1). "
                     "Filter tenant-wide rows with app.scope.row_in_scope and mark the read "
                     "'# guard: scope-filtered':\n" + "\n".join(bad))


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


def test_forward_numbers_start_at_the_current_period():
    call = re.compile(r"\bportfolio\(db,")
    bad = []
    for path in sorted(APP.rglob("*.py")):
        lines = path.read_text().splitlines()
        for n, line in enumerate(lines):
            if not call.search(line) or line.lstrip().startswith("def "):
                continue
            # The call itself, its continuation lines, or a start computed just above it.
            near = "\n".join(lines[max(0, n - 4):n + 3])
            if "guard: whole span" in line or "forward_start(" in near:
                continue
            bad.append(f"{path.relative_to(APP).as_posix()}:{n + 1}: {line.strip()[:120]}")
    assert not bad, ("A number about what still has to happen must count the current period and later only "
                     "(calc.periods.forward_start); mark a call that shows a chosen range '# guard: whole span':\n" + "\n".join(bad))


def test_capacity_errors_are_not_swallowed_as_broken_plans():
    bad = []
    for path in sorted((APP / "routers").glob("*.py")):
        lines = path.read_text().splitlines()
        for n, line in enumerate(lines):
            if not re.match(r"\s*except Exception", line):
                continue
            body = "\n".join(lines[max(0, n - 8):n])
            if "compute(" not in body and "_plan_model(" not in body:
                continue
            if not re.search(r"except \(?[^)\n]*\bBusy\b[^)\n]*TooMany", body):
                bad.append(f"routers/{path.name}:{n + 1}")
    assert not bad, ("Re-raise calc.cache.Busy / TooMany before 'except Exception' around a calculation: a busy "
                     "server is not a broken plan (RC7-4):\n" + "\n".join(bad))


def test_days_are_grouped_by_period_once():
    """Performance pass: scanning every day of the plan once per period was quadratic (a
    3-year plan at Day grain did ~1.2 million comparisons per table). Group the days once
    with Ctx.days_in(grain) instead."""
    pat = re.compile(r"for d in (?:ctx|self)\.span\.days if (?:period_of\(d, \w+\)|month_start\(d\)) ==")
    bad = [f"{p.relative_to(APP)}:{i}" for p in APP.rglob("*.py")
           for i, line in enumerate(p.read_text().splitlines(), 1) if pat.search(line)]
    assert not bad, bad


def test_db_commits_before_the_response_is_sent():
    """get_db commits in its teardown; only scope="function" runs that before the response (RC8-6)."""
    bad = [f"{rel}:{n}" for rel, n, line in _lines({"db.py"})
           if re.search(r"Depends\(\s*get_db\s*\)", line)]
    assert not bad, 'use Depends(get_db, scope="function") so the commit happens before the reply: ' + ", ".join(bad)
    from fastapi.routing import APIRoute
    from app.config import Settings
    from app.main import create_app

    def walk(routes):
        for r in routes:
            inner = getattr(r, "original_router", None) or getattr(r, "router", None)
            if isinstance(r, APIRoute):
                yield r
            elif inner is not None and hasattr(inner, "routes"):
                yield from walk(inner.routes)

    def deps(dep):
        for d in dep.dependencies:
            yield d
            yield from deps(d)

    from app.db import get_db
    wrong, seen = [], 0
    for route in walk(create_app(Settings(env="development", auth_disabled=True)).routes):
        for d in deps(route.dependant):
            if d.call is get_db:
                seen += 1
                if d.scope != "function":
                    wrong.append(f"{sorted(route.methods)} {route.path}")
    assert seen > 100, f"expected the routes to use get_db, saw {seen}"
    assert not wrong, "get_db must be function-scoped: " + ", ".join(wrong)


def test_interval_length_comes_from_the_data():
    """Interval rows use engine.interval_length (data spacing, Settings fallback): RB8-1 found the
    FTE-demand and billable paths still reading the Settings interval after #79 fixed volume."""
    bad = [f"{rel}:{n}" for rel, n, line in _lines()
           if rel.startswith("calc/") and re.search(r"""get\(\s*["']interval_minutes["']""", line)
           and "guard: notional interval" not in line]
    assert not bad, "use engine.interval_length(ctx, day, spacing) for interval rows: " + ", ".join(bad)


def test_no_dataset_wide_grain_from_the_first_row():
    """A plan's demand can mix grains across channels; read each row's own _grain (RB8-6)."""
    bad = [f"{rel}:{n}" for rel, n, line in _lines()
           if re.search(r"""\[0\]\s*(\.get\(|\[)\s*["']_grain["']""", line) and "guard: one upload" not in line]
    assert not bad, "read each row's own _grain (engine._rows_by_grain), not the first row's: " + ", ".join(bad)


def test_json_is_parsed_only_by_the_intake_guard():
    """The push route parsed JSON with plain json.loads, outside the guard (RA8-3)."""
    bad = [f"{rel}:{n}" for rel, n, line in _lines({"api_route.py"})
           if re.search(r"json\.loads\(|\bawait\s+request\.json\(|orjson|ujson", line)
           and "guard: not request data" not in line]
    assert not bad, "parse request JSON with app.api_route.decode_json / read_json: " + ", ".join(bad)


def test_shortfall_headlines_count_from_the_current_period():
    """Every number that says how short a plan is, or where to act, starts at the current period."""
    pat = re.compile(r"""["'](weeks_short|periods_short|peak_hiring_need|peak_shortfall|worst_gap|top_shortfalls|further_hiring_need)["']\s*:""")
    helpers = re.compile(r"shortfall_stats\(|forward_keys\(|forward_start\(|_short_stats\(|_need_ahead\(")
    files: dict[str, list[str]] = {}
    for path in sorted(APP.rglob("*.py")):
        files[path.relative_to(APP).as_posix()] = path.read_text().splitlines()
    bad = []
    for rel, lines in files.items():
        if rel == "calc/periods.py":
            continue
        for i, line in enumerate(lines):
            if not pat.search(line) or "guard: forward" in line or "guard: whole span" in line:
                continue
            if not any(helpers.search(x) for x in lines[max(0, i - 30):i + 1]):
                bad.append(f"{rel}:{i + 1}")
    assert not bad, ("count shortfall headlines from the current period with calc.periods.shortfall_stats, "
                     "or mark the line '# guard: whole span (why)': " + ", ".join(bad))


def test_admin_visible_columns_use_one_rule():
    """Save and read paths both call admin_column_allowed; no other module judges columns itself."""
    src = (APP / "access.py").read_text()
    for fn in ("def is_visible_column", "def sort_extra_columns"):
        body = src.split(fn, 1)[1].split("\ndef ", 1)[0]
        assert "admin_column_allowed(" in body, fn
    bad = [f"{rel}:{n}" for rel, n, line in _lines({"access.py"})
           if re.search(r"\b(is_pii_column|_word_pii|_squashed_pii)\(", line)]
    assert not bad, "judge viewer columns with access.is_visible_column / clean_extra_columns: " + ", ".join(bad)


def test_image_python_is_the_tested_python():
    """RA9-8: the API image's Python minor must be the one CI tests (a 3.15 image PR was green
    because CI ran 3.13)."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[2]
    image = set(re.findall(r"FROM python:(\d+\.\d+)", (root / "backend/Dockerfile").read_text()))
    ci = set(re.findall(r'python-version:\s*"(\d+\.\d+)"', (root / ".github/workflows/ci.yml").read_text()))
    assert image and image == ci, (image, ci)


def test_whole_percent_upload_columns_use_pct_float():
    """RB10-6: a whole-percent upload column read with to_float takes "26%" as 0.26 %."""
    text = (APP / "domain.py").read_text() if "APP" in globals() else (Path(__file__).resolve().parents[1] / "app" / "domain.py").read_text()
    bad = re.findall(r'"(\w+_pct)": to_float\(', text)
    # The FTE-demand shrinkage column is a fraction or a percent (> 1 is divided by 100), so "12%" -> 0.12 is right.
    assert set(bad) <= {"shrinkage_pct"}, bad

def test_regexes_are_linear():
    """RA10-2: every module-level pattern in app/ runs in bounded time on user-controlled text.
    A pattern with overlapping runs around a required character backtracks polynomially: the
    round-9 number pattern took 35 s on a 900-character cell of spaces and digits, holding the
    whole API. The shapes below are 300-1,000 characters: a linear pattern does each in well under
    a millisecond, the old one took seconds."""
    import importlib
    import pkgutil
    import time

    import app

    patterns = {}
    for mod in pkgutil.walk_packages(app.__path__, "app."):
        m = importlib.import_module(mod.name)
        for name, obj in vars(m).items():
            if isinstance(obj, re.Pattern):
                patterns[f"{mod.name}.{name}"] = obj
    assert len(patterns) > 10
    k = 300
    corpus = []
    for a, b in [(" ", "1"), ("1", " "), (".", "1"), (",", "1"), ("1", "."), ("a", " "), ("-", "1"), ("0", ":")]:
        corpus += [a * k + b * k + a * k + "x", (a + b) * k + "\x00", b * 3 * k + "!"]
    slow = []
    for name, pat in patterns.items():
        for s in corpus:
            s = s if isinstance(pat.pattern, str) else s.encode()
            t0 = time.perf_counter()
            pat.search(s)
            pat.fullmatch(s)
            if time.perf_counter() - t0 > 0.05:
                slow.append(f"{name} on {s[:6]!r}... ({len(s)} chars)")
                break
    assert not slow, "backtracking pattern(s): " + "; ".join(slow)


def test_upload_routes_localise_raw_rows_before_deriving_from_them():
    """RB11-10: routes that built rows from a raw file (leavers, raw shrinkage, the shift
    schedule's long form) or saved dates with no gate read dates value by value. Every route
    function that derives rows from an upload calls _localized(...) or dq.start(...) first."""
    import ast
    src = (Path(__file__).resolve().parents[1] / "app" / "routers" / "data.py").read_text()
    tree = ast.parse(src)
    derive = ("_from_raw", "roster_wide_to_long")      # (roster_long_count is only the size cap)
    bad = []
    for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
        if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ("post",) for d in fn.decorator_list):
            continue
        calls = [(c.lineno, getattr(c.func, "attr", getattr(c.func, "id", ""))) for c in ast.walk(fn) if isinstance(c, ast.Call)]
        first_derive = min((ln for ln, name in calls if any(name.endswith(d) for d in derive)), default=None)
        if first_derive is None:
            continue
        prepared = [ln for ln, name in calls if name in ("_localized", "start") and ln <= first_derive]
        if not prepared:
            bad.append(fn.name)
    assert not bad, bad


def _unchecked_writes(src: str) -> list[int]:
    """Lines of post/put/patch/delete calls on an HTTP test client whose result is thrown away:
    a bare statement, an awaited one, or ``_ = ...``. HTTP clients are the shared fixtures and
    any name the file binds to ``TestClient(...)`` (Gitar on #140: only client/c were seen)."""
    import ast
    tree = ast.parse(src)
    clients = {"client", "c", "secured", "first", "second", "cl"}
    for n in ast.walk(tree):
        if isinstance(n, ast.withitem) and isinstance(n.context_expr, ast.Call) \
                and getattr(n.context_expr.func, "id", "") == "TestClient" and isinstance(n.optional_vars, ast.Name):
            clients.add(n.optional_vars.id)
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", "") == "TestClient":
            clients |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    lines = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr):
            v = n.value
        elif isinstance(n, ast.Assign) and all(isinstance(t, ast.Name) and t.id == "_" for t in n.targets):
            v = n.value
        else:
            continue
        v = v.value if isinstance(v, ast.Await) else v
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr in ("post", "put", "patch", "delete"):
            r = v.func.value
            if (isinstance(r, ast.Call) and getattr(r.func, "id", "") == "TestClient") or ast.unparse(r).split(".")[-1] in clients:
                lines.append(n.lineno)
    return sorted(lines)


def test_test_write_calls_check_their_status():
    """RE12-3: setup calls whose status was never read turned three regression tests vacuous
    (notes sent to a route that refused them with 422, so nothing was tested). Every write call
    on an HTTP test client whose result is thrown away must assert its status."""
    bare = [f"{path.name}:{ln}" for path in sorted(Path(__file__).resolve().parent.glob("test_*.py"))
            for ln in _unchecked_writes(path.read_text())]
    assert not bare, f"write calls with no status check (wrap in assert ... .status_code == N): {bare}"


def test_write_status_guard_sees_every_form():
    src = (
        "async def t():\n"
        "    tc = TestClient(app)\n"
        "    tc.post('/x')\n"
        "    _ = client.put('/x')\n"
        "    await c.delete('/x')\n"
        "    with TestClient(app) as admin_client:\n"
        "        admin_client.patch('/x')\n"
        "    TestClient(app).post('/x')\n"
        "    s.put(key)\n"
        "    assert client.post('/x').status_code == 200\n"
    )
    assert _unchecked_writes(src) == [3, 4, 5, 7, 8]


def test_business_area_guard_sees_every_form(tmp_path):
    """The rule below catches either quote style, keyword field lists and lists or constants
    that are not BA_FIELDS[...] (Gitar on #136)."""
    import ast
    import re
    pat = r're\.(sub|compile)\(\s*r?["\'](\[\^a-z0-9|\[\\s_\])'
    assert re.search(pat, "re.sub(r'[^a-z0-9]+', '', h)") and re.search(pat, 're.compile(r"[\\s_]+")')
    assert not re.search(pat, 're.sub(r"\\d+", "", h)')
    src = ("F = BA_FIELDS['x']\nG = ('a',)\nvisible_rows(r, a, F)\nvisible_rows(r, a, G)\n"
           "visible_rows(r, a, ba_fields=['b'])\nfoo(ba_fields=BA_FIELDS['y'])\nfoo(ba_fields=('c',))\n"
           "visible_rows(r, a, F, ba_fields=('d',))\n")
    assert _business_area_field_lists(ast.parse(src)) == [4, 5, 7, 8]

def test_whole_file_reads_in_routes_use_the_fair_read_lane():
    """RA12-6: a route that decodes a whole organisation-wide file (the shift schedule or the
    headcount file) does it inside ``with heavy_read():``, so two viewers cannot hold every
    pooled connection and most of the CPU while another tenant waits."""
    import ast
    heavy = {"roster_wide", "headcount"}
    bad = []
    for path in sorted((Path(__file__).resolve().parents[1] / "app" / "routers").glob("*.py")):
        tree = ast.parse(path.read_text())
        guarded: set[int] = set()
        for w in ast.walk(tree):
            if isinstance(w, ast.With) and any(isinstance(i.context_expr, ast.Call)
                                               and getattr(i.context_expr.func, "id", "") == "heavy_read" for i in w.items):
                guarded |= {n.lineno for n in ast.walk(w) if hasattr(n, "lineno")}
        for c in ast.walk(tree):
            if (isinstance(c, ast.Call) and getattr(c.func, "id", "") == "ds_get" and len(c.args) >= 3
                    and all(isinstance(a, ast.Constant) for a in c.args[1:3])
                    and c.args[1].value in heavy and c.args[2].value == "global" and c.lineno not in guarded):
                bad.append(f"{path.name}:{c.lineno}")
    assert not bad, f"whole-file reads outside heavy_read(): {bad}"

def _business_area_field_lists(tree) -> list[int]:
    """Lines where visible_rows gets a field list (third argument, ``ba_fields=`` or ``fields=``),
    or any call gets ``ba_fields=``, that is not BA_FIELDS[...] or a module name bound to it."""
    import ast

    def is_ba_fields(v: ast.AST) -> bool:
        return isinstance(v, ast.Subscript) and ast.unparse(v.value).split(".")[-1] == "BA_FIELDS"
    aliases = {t.id for n in tree.body if isinstance(n, ast.Assign) and is_ba_fields(n.value)
               for t in n.targets if isinstance(t, ast.Name)}

    def ok(v: ast.AST) -> bool:
        return is_ba_fields(v) or (isinstance(v, ast.Name) and v.id in aliases)
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        is_vr = getattr(node.func, "id", getattr(node.func, "attr", "")) == "visible_rows"
        given = [node.args[2]] if is_vr and len(node.args) >= 3 else []
        given += [k.value for k in node.keywords if k.arg == "ba_fields" or (is_vr and k.arg == "fields")]
        if any(not ok(v) for v in given):
            lines.append(node.lineno)
    return sorted(lines)


def test_one_business_area_rule():
    """RA12-1/RA12-5: two header rules and two "organisation-wide key" tests disagreed. Headers are
    compared with scope.header_key, a row's business area is read with scope.ba_of over
    scope.BA_FIELDS, and org-wide keys are tested with scope.is_org_wide_key."""
    import ast
    import re
    from pathlib import Path

    # Lines whose "[^a-z0-9...]" cleaning is not a header rule: (file, text on the line), with why.
    NOT_HEADER_RULES = {("config.py", "DEV_USER"): "cleans the DEV_USER name, not a column header"}

    app = Path(__file__).resolve().parents[1] / "app"
    bad = []
    for path in sorted(app.rglob("*.py")):
        if path.name == "scope.py" or "__pycache__" in path.parts:
            continue
        src = path.read_text()
        rel = path.relative_to(app).as_posix()
        if re.search(r'startswith\("location\|"\)', src):
            bad.append(f"{rel}: tests a location key itself (use is_org_wide_key)")
        # Any re.sub/compile on a "[^a-z0-9..." or "[\s_]..." class, either quote (Gitar on #136).
        for m in re.finditer(r're\.(sub|compile)\(\s*r?["\'](\[\^a-z0-9|\[\\s_\])', src):
            line = src[src.rfind("\n", 0, m.start()) + 1:src.find("\n", m.start())]
            if not any(f == rel and mark in line for f, mark in NOT_HEADER_RULES):
                bad.append(f"{rel}:{src.count(chr(10), 0, m.start()) + 1}: its own header normaliser (use header_key)")
        bad += [f"{rel}:{ln}: a business-area field list of its own (use BA_FIELDS[kind])"
                for ln in _business_area_field_lists(ast.parse(src))]
    assert not bad, bad

def test_every_plan_owned_table_carries_the_history_lock():
    """RD12-1: app.hiring_actuals (003) was the one table owned by a plan without the History
    lock. Every table that references app.plans must have a BEFORE INSERT OR UPDATE OR DELETE
    trigger calling plan_tables_guard or plan_locked_guard, unless it is listed here with why."""
    import re
    from pathlib import Path

    allowed = {
        "plan_whatif": "a personal what-if overlay, never part of the plan of record",
        "plan_baselines": "immutable snapshots with their own guard",
        "activity": "a log",
        "plans": "the plan row itself (plans_guard)",
    }
    sql = "\n".join(p.read_text() for p in sorted((Path(__file__).resolve().parents[2] / "db" / "migrations").glob("*.sql")))
    owned = set()
    for m in re.finditer(r"CREATE TABLE app\.(\w+) \((.*?)\n\);", sql, re.S):
        if re.search(r"REFERENCES app\.plans\s*\(id\)", m.group(2)):
            owned.add(m.group(1))
    for m in re.finditer(r"ALTER TABLE app\.(\w+) ADD COLUMN \w+ bigint[^;]*REFERENCES app\.plans", sql):
        owned.add(m.group(1))
    locked = set(re.findall(r"CREATE TRIGGER \w+ BEFORE INSERT OR UPDATE OR DELETE ON app\.(\w+)\s+FOR EACH ROW EXECUTE FUNCTION "
                            r"app\.(?:plan_tables_guard|plan_locked_guard)\(\)", sql))
    assert "hiring_actuals" in owned and "plan_tables" in owned
    missing = sorted(owned - locked - set(allowed))
    assert not missing, f"plan-owned tables without the History lock: {missing}"
