"""RB11-8 / RB12-9: stored snapshots must never keep old engine results.

ENGINE_VERSION is now derived from the engine's source code (app/calc/version.py), so it
changes whenever that code changes and every stored snapshot is recalculated on its next
read. The pinned results in tests/fixtures/engine_golden.json show a reviewer which plans a
change moved; when a change is meant to move them, regenerate with
``.venv/bin/python -m tests.engine_golden --write`` and say why in the PR."""

import json
import shutil

from app.calc import version
from app.routers import planning
from tests.engine_golden import FIXTURE, cases, digests


def test_engine_results_match_the_pins():
    pinned = json.loads(FIXTURE.read_text())["digests"]
    got = digests()
    assert set(got) == set(pinned), "cases added or removed: run `python -m tests.engine_golden --write`."
    changed = sorted(k for k in got if got[k] != pinned[k])
    assert not changed, (f"Engine results changed for {changed}. ENGINE_VERSION follows the code by itself; if "
                         "the change is intended, run `python -m tests.engine_golden --write` and explain it in the PR.")


def test_engine_version_is_the_source_hash():
    assert planning.ENGINE_VERSION == version.ENGINE_VERSION
    assert version.ENGINE_VERSION == f"{version.LABEL}+{version.source_hash()}"


def test_engine_sources_cover_every_module_the_engine_reads():
    names = {p.relative_to(version.APP_DIR).as_posix() for p in version.engine_sources()}
    # The engine, the modules it imports (directly, "from . import x" and through other
    # modules) and the input loader.
    assert {"calc/engine.py", "calc/supply_model.py", "calc/roles.py", "calc/deflection.py", "calc/cost.py",
            "calc/intervals.py", "calc/util.py", "calc/loader.py", "erlang.py", "scope.py"} <= names


def test_engine_sources_include_existing_ancestor_package_initializers():
    sources = set(version.engine_sources())
    initializers = set()
    for root in version.ROOTS:
        parts = root.split(".")
        for end in range(1, len(parts)):
            initializer = version.APP_DIR.joinpath(*parts[1:end]) / "__init__.py"
            if initializer.is_file():
                initializers.add(initializer)

    assert initializers
    assert initializers <= sources


def test_any_edit_to_engine_code_changes_the_version(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(version.APP_DIR, app, ignore=shutil.ignore_patterns("__pycache__"))
    before = version.source_hash(app)
    for rel in ("calc/roles.py", "calc/supply_model.py", "erlang.py"):
        f = app / rel
        original = f.read_text()
        f.write_text(original + "\n# edited\n")
        assert version.source_hash(app) != before, rel
        f.write_text(original)
    assert version.source_hash(app) == before
    # A module nobody in the engine imports does not change it.
    (app / "routers" / "planning.py").write_text("# edited\n")
    assert version.source_hash(app) == before


def test_every_plan_type_and_channel_model_is_pinned():
    seen = {(inp.plan["plan_type"], inp.plan["channel"], grain) for inp, grain in cases().values()}
    types = {t for t, _c, _g in seen}
    assert {"Volume Based", "FTE Demand Based", "Billable Hours Based", "FTE Based",
            "FTE Based Billable Transaction"} <= types
    assert {c for _t, c, _g in seen} >= {"Voice", "Chat", "Back Office", "Outbound"}
    assert {g for _t, _c, g in seen} >= {"week", "month", "day"}
