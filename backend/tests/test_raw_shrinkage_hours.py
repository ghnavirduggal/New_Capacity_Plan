"""Raw back-office activity files: hours typed as hh:mm, and what counts as lent staff."""

import pytest

from app.domain import _bo_bucket, shrinkage_from_raw


@pytest.mark.parametrize("column", ["Time", "Hours"])
def test_back_office_hours_written_as_hh_mm(column):
    rows = [{"Date": "2027-01-04", "Business Area": "Retail", "Activity": a, column: h}
            for a, h in (("Staff complement", "08:00"), ("Downtime", "1:30"), ("Diverted", 0.5))]
    (day,) = shrinkage_from_raw("bo", rows)["daily"]
    assert (day["Base Hours"], day["OOO Hours"], day["In Office Hours"]) == (8.0, 1.5, 0.5)


def test_lent_staff_is_read_at_the_start_of_a_word():
    assert [_bo_bucket(a) for a in ("Lend staff", "Staff lending", "staff_lend")] == ["lend_staff"] * 3
    assert [_bo_bucket(a) for a in ("Calendar admin", "Blended work")] == ["other"] * 2
