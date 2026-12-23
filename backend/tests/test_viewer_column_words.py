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


def test_guarded_words_refused_in_any_order():
    """RA11-1 / RA11-3: a means-of-contact or leadership word is visible only inside a listed work
    phrase, whatever the order, brackets or plural ("Contact (Home)", "Line - Work", "Contact(s)",
    "Lead (Team)"). Every guarded word with every other vocabulary word, in nine forms, is refused."""
    from app.access import GUARDED_NEXT_OK, GUARDED_PREV_OK, GUARDED_WORDS, VIEWER_COLUMN_WORDS, admin_column_allowed
    leaks = []
    for g in sorted(GUARDED_WORDS):
        partners = GUARDED_NEXT_OK.get(g, frozenset()) | GUARDED_PREV_OK.get(g, frozenset()) | {"of", "business"}
        for q in sorted(VIEWER_COLUMN_WORDS - partners - {g, "s"}):
            for h in (f"{g} {q}", f"{q} {g}", f"{g} ({q})", f"{q} ({g})", f"{g} - {q}", f"{g}(s) {q}", f"{q} {g}(s)",
                      f"{q}'s {g}", f"{g} of {q}"):
                if admin_column_allowed(h):
                    leaks.append(h)
    assert not leaks, leaks[:20]
    for w in sorted(VIEWER_COLUMN_WORDS):
        for tail in ("Contact", "Contacts", "Contact 2"):
            assert not admin_column_allowed(f"{w} {tail}"), f"{w} {tail}"
    for w in ("business", "contract", "service", "home", "work", "lead", "personal", "mobile", "escalation", "routing"):
        assert not admin_column_allowed(f"{w} Number") and not admin_column_allowed(f"{w} ID"), w


def test_home_with_a_place_in_any_order():
    from app.access import HOME_PLACES_ANY, admin_column_allowed
    for p in sorted(HOME_PLACES_ANY):
        for h in (f"Home {p}", f"{p} (Home)", f"{p} - Home", f"{p} of Home"):
            assert not admin_column_allowed(h), h


def test_work_phrases_with_guarded_words_stay_visible():
    from app.access import admin_column_allowed
    for h in ("Account Type", "Client Account", "Routing Profile", "Escalation Tier", "Home Site", "Lead Time",
              "Pod Lead Ratio", "Line of Business", "Service Line", "Contact Centre", "Contact Type"):
        assert admin_column_allowed(h), h


def test_entity_heads_have_no_person_heads():
    """Heads a person can own are deliberately not ENTITY_HEADS (RA10-1, RA11-3)."""
    from app.access import ENTITY_HEADS
    assert not {"business", "contract", "service", "escalation", "routing"} & ENTITY_HEADS


# RA12-7 (decision): an address or contact in a column a tenant admin made visible is hidden
# by its value, whatever the header ("Remote City", "Worker Location" passed the word rule).
@_pytest.mark.parametrize("value", ["12 Baker Street", "Flat 2, 14 Mill Road", "SW1A 1AA", "M1 4BT", "CA 90210", "90210-1234", "212-555-0187",
                                    "jo.bloggs@example.com", "+44 7700 900123", "07700 900123", "(212) 555-0187 x12"])
def test_viewer_column_value_masks_contact(value):
    from app.access import HIDDEN, mask_row

    extra = frozenset({_norm("Worker Location")})
    assert mask_row({"Worker Location": value}, extra)["Worker Location"] == HIDDEN


@_pytest.mark.parametrize("value", ["Leeds", "Glasgow site", "Floor 3", "Team 40", "Desk 14", "North West", "2030-01-07",
                                    "09:00-17:00", "B12", "2030-01-07 09:00", "12345", "Queue 10234"])
def test_viewer_column_value_keeps_work_values(value):
    from app.access import mask_row

    extra = frozenset({_norm("Worker Location")})
    assert mask_row({"Worker Location": value}, extra)["Worker Location"] == value


def test_value_mask_applies_only_to_admin_added_columns():
    """Built-in work columns (a site, a team) are judged by header, as before."""
    from app.access import ROSTER_SAFE_FIELDS, mask_row

    builtin = next(iter(sorted(ROSTER_SAFE_FIELDS)))
    assert mask_row({builtin: "12 Baker Street"})[builtin] == "12 Baker Street"
