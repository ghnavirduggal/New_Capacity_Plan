"""Every feature spec in docs/specs has the template's sections and a valid status
(docs/specs/README.md)."""
import re
from pathlib import Path

import pytest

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
