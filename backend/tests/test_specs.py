"""Every feature spec in docs/specs has the template's sections and a valid status
(docs/specs/README.md)."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SPECS = Path(__file__).resolve().parents[2] / "docs" / "specs"
REQUIRED = ("Purpose", "Users and access", "Inputs", "Rules", "Edge cases",
            "Shared rules used", "Out of scope", "Review")
STATUSES = ("Draft", "Agreed", "Built")


def _specs():
    return sorted(p for p in SPECS.glob("*.md") if re.match(r"\d{4}-", p.name))


def test_template_has_every_section():
    text = (SPECS / "TEMPLATE.md").read_text()
    assert [s for s in REQUIRED if f"\n## {s}\n" not in text] == []


@pytest.mark.parametrize("path", _specs(), ids=lambda p: p.name)
def test_spec_has_sections_and_status(path):
    text = path.read_text()
    assert [s for s in REQUIRED if f"\n## {s}\n" not in text] == [], "missing sections"
    m = re.search(r"^Status: (\w+)", text, re.M)
    assert m and m.group(1) in STATUSES, f"Status must be one of {STATUSES}"
    if m.group(1) == "Built":
        review = text.split("\n## Review\n", 1)[1]
        rows = [r for r in review.splitlines() if r.startswith("|") and not r.startswith("|--")][1:]
        assert rows and all(r.split("|")[2].strip() for r in rows), "a Built spec needs every Review row filled in"


def test_spec_numbers_are_unique():
    nums = [p.name[:4] for p in _specs()]
    assert len(nums) == len(set(nums))


def test_pr_template_and_spec_check_name_the_spec_cases():
    """RE12-4a (decision): a checklist of the cases that need a spec, and a light CI check that a
    PR says which spec it follows or why none is needed."""
    root = Path(__file__).resolve().parents[2]
    tpl = (root / ".github" / "pull_request_template.md").read_text()
    for case in ("A page, endpoint, upload or export", "A calculation", "A setting, alert or permission",
                 "combines numbers across plans or scopes"):
        assert case in tpl, case
    wf = (root / ".github" / "workflows" / "spec-check.yml").read_text()
    assert "github.event.pull_request.body" in wf and "BODY:" in wf      # passed as data, never interpolated in the script
    assert "docs/specs/" in wf and "dependabot[bot]" in wf


def _spec_check(body):
    root = Path(__file__).resolve().parents[2]
    wf = yaml.safe_load((root / ".github" / "workflows" / "spec-check.yml").read_text())
    script = wf["jobs"]["spec"]["steps"][0]["run"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    return subprocess.run([sys.executable, "-c", script], env={**os.environ, "BODY": body}, capture_output=True).returncode


def test_spec_check_refuses_an_untouched_template():
    """B10-1: the template's own sentence names docs/specs/README.md, which passed the check."""
    tpl = (Path(__file__).resolve().parents[2] / ".github" / "pull_request_template.md").read_text()
    old = "## Spec\n\nDoes this PR add or change any of these? Then it needs a spec (docs/specs/README.md).\n- [ ] A page\n"
    for body in (tpl, tpl.replace("\n", "\r\n"), old, "## Spec\nfix typo in the docs", ""):
        assert _spec_check(body) == 1, body
    for spec in ("docs/specs/0001-settings-ranges.md", "No spec needed: typo", "Spec not needed (bug fix)"):
        assert _spec_check(tpl.replace("## Spec\n", f"## Spec\n{spec}\n")) == 0, spec
