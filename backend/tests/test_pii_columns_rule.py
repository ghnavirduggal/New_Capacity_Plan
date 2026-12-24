"""RA7-1: a personal-detail column is refused whether it is written as words ("Badge ID"),
as one word from an HR-system export ("BADGEID", "EMPLID", "PERNR") or re-spaced to dodge the
word rule ("Bad Ge Id"), and the read path judges the roster's real header with the same rule
the save path uses, so no saved extra column can unmask a refused one."""

from __future__ import annotations

import pytest

from app.access import _norm, admin_column_allowed, clean_extra_columns, is_pii_column, is_visible_column
from tests.test_pii_and_keys import ALLOWED, REFUSED

ONE_WORD = ["NI Number", "NINUMBER", "HRID", "HRREF", "BADGEID", "EMPLID", "EmplID", "Empl ID", "PERNR", "EMPREF",
            "PERSONID", "WORKERID", "AVAYAID", "Avaya ID", "GENESYSID", "Genesys ID", "Workday ID", "EID", "EE ID",
            "PAYRATE", "PAYGRADE", "SOEID", "LANID", "NT Login", "LineMgr", "TeamLeader"]
MORE_ALLOWED = ["Queue ID", "Campaign ID", "Team ID", "Site ID", "Class ID", "Pod ID", "Desk No", "Dept No", "Wave No",
                "Batch No", "Position ID", "Org Unit ID", "Building No", "Contract ID", "Payments", "Leader Board",
                "Shift Lead Flag", "Agent Count", "Client Account", "Routing Profile"]


@pytest.mark.parametrize("col", ONE_WORD)
def test_one_word_hr_identifiers_refused(col):
    assert is_pii_column(col), col


def _respaced(h: str):
    flat = h.replace(" ", "")
    for i in range(1, len(flat)):
        yield flat[:i] + " " + flat[i:]
    for sep in (".", "_", "-"):
        yield sep.join(h.split())


@pytest.mark.parametrize("col", REFUSED + ONE_WORD)
def test_respaced_refused_headers_refused(col):
    missed = [v for v in _respaced(col) if not is_pii_column(v)]
    assert not missed, missed


@pytest.mark.parametrize("col", MORE_ALLOWED)       # ALLOWED: test_pii_and_keys.py
def test_operational_columns_still_allowed(col):
    assert not is_pii_column(col), col


def test_read_path_judges_the_real_header():
    # The red team's bypass: save "Lin E M Gr", then read the roster's "Line Mgr".
    ok, _refused = clean_extra_columns(["Lin E M Gr", "Bad Ge Id", "Shift Code"])
    extra = frozenset(_norm(c) for c in ok)
    assert not is_visible_column("Line Mgr", extra)
    assert not is_visible_column("Badge ID", extra)
    assert is_visible_column("Shift Code", extra)


@pytest.mark.parametrize("col", REFUSED + ONE_WORD + ALLOWED + MORE_ALLOWED)
def test_save_and_read_agree(col):
    """Guard: whatever spelling is saved, a roster column with the same squashed name is shown
    to viewers exactly when the save accepted it."""
    for saved in [col, *_respaced(col)]:
        ok, _ = clean_extra_columns([saved])
        extra = frozenset(_norm(c) for c in ok)
        assert is_visible_column(col, extra) == (bool(ok) and admin_column_allowed(col)), (saved, col)
        if is_pii_column(col):
            assert not is_visible_column(col, extra), (saved, col)
