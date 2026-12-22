"""RA8-4: the columns a tenant admin makes visible to viewers are judged by a vocabulary of
work-attribute words (an allow-list), at save AND at read, so personal headers that no deny
list names yet ("Advisor ID", "Postal Code", "Agent Alias") stay hidden."""

from __future__ import annotations

import pathlib

import pytest

from app.access import (_norm, admin_column_allowed, clean_extra_columns, is_visible_column,
                        sort_extra_columns)

DATA = pathlib.Path(__file__).parent / "data"


def _lines(name: str) -> list[str]:
    return [ln.strip() for ln in (DATA / name).read_text().splitlines() if ln.strip() and not ln.startswith("#")]


PII = _lines("pii_headers.txt")
BENIGN = _lines("benign_headers.txt")


@pytest.mark.parametrize("col", PII)
def test_personal_headers_cannot_be_made_visible(col):
    assert not admin_column_allowed(col), col
    ok, _refused = clean_extra_columns([col])
    assert ok == []
    assert not is_visible_column(col, frozenset({_norm(col)}))


@pytest.mark.parametrize("col", BENIGN)
def test_work_headers_can_be_made_visible(col):
    assert admin_column_allowed(col), col
    ok, _ = clean_extra_columns([col])
    assert is_visible_column(col, frozenset(_norm(c) for c in ok))


def test_refusals_are_sorted_by_reason():
    ok, personal, unknown = sort_extra_columns(["Shift Code", "Advisor ID", "Sussex Site", "Badge"])
    assert ok == ["Shift Code"] and personal == ["Advisor ID", "Badge"] and unknown == ["Sussex Site"]


def test_column_saved_before_the_rule_change_is_masked():
    """Fail closed: a risky column already in the stored list is not shown after deploy."""
    stored = frozenset({_norm("Advisor ID"), _norm("Postal Code")})
    assert not is_visible_column("Advisor ID", stored)
    assert not is_visible_column("Postal Code", stored)


def test_hash_reads_as_number():
    """Review on #98: "Desk #" is allowed like "Desk No"; a person's number and a bare "#" are not."""
    assert admin_column_allowed("Desk #") and admin_column_allowed("Queue #")
    assert not admin_column_allowed("Emp #") and not admin_column_allowed("Staff #") and not admin_column_allowed("#")
