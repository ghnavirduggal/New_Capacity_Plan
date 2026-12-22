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


# ---- RA9-1: identifier words need an organisation word before them ----

import pytest as _pytest

from app.access import ENTITY_HEADS, VIEWER_COLUMN_WORDS
from app.access import admin_column_allowed as _allowed


@_pytest.mark.parametrize("head", ["home", "work", "lead", "previous", "account", "contact", "licence", "license", "line", "profile"])
@_pytest.mark.parametrize("tail", ["name", "id", "number", "no", "#", "code", "ref"])
def test_person_head_identifier_tails_refused(head, tail):
    assert not _allowed(f"{head.title()} {tail.title()}")


def test_every_non_entity_word_refuses_identifier_tails():
    """Guard: a new vocabulary word that is not an organisation thing can never head an ID."""
    leaks = [f"{w} {t}" for w in VIEWER_COLUMN_WORDS - ENTITY_HEADS for t in ("ID", "Name", "Number")
             if _allowed(f"{w} {t}")]
    assert leaks == []


def test_org_identifiers_still_allowed():
    for col in ("Site Code", "Desk #", "Team Name", "Queue ID", "Home Site", "Shift Code"):
        assert _allowed(col), col


def test_contact_means_words_never_last():
    """RA10-1: no allowed word turns a means of contact into a visible column."""
    from app.access import VIEWER_COLUMN_WORDS, admin_column_allowed
    for w in sorted(VIEWER_COLUMN_WORDS):
        for tail in ("Contact", "Contacts", "Account", "Contact 2", "Account 01"):
            assert not admin_column_allowed(f"{w} {tail}"), f"{w} {tail}"
        if w not in {"service", "product"}:
            assert not admin_column_allowed(f"{w} Line"), f"{w} Line"
    for w in ("business", "contract", "service", "home", "work", "lead", "personal", "mobile"):
        assert not admin_column_allowed(f"{w} Number") and not admin_column_allowed(f"{w} ID"), w
