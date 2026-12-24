"""Regression tests for review RA6-4 (columns a tenant admin may make visible to viewers:
logins, contact details, names, pay and special-category data are refused, matched on the
words of the header so operational columns are allowed) and RA6-6 (API keys of a person
who is deactivated are reported and flagged; new keys expire after a year by default)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.access import clean_extra_columns, is_pii_column
from tests.test_api_db import as_
from tests.test_integrations import TADMIN, env, make_key  # noqa: F401 - module fixture (own database)

REFUSED = ["UPN", "User Principal Name", "SAMAccountName", "Emp #", "Staff #", "Domain Account", "AD Account",
           "Network Account", "Genesys Account", "Extension", "Ext", "Tel", "Landline", "Boss", "Car Reg", "Licence Plate",
           "Known As", "Forename", "Given Name", "Preferred Name", "Display Name", "Staff Name", "Union Member",
           "Trade Union", "Criminal Record", "Right to Work", "Sickness Days", "Pay Rate", "Salary", "Gender", "DOB",
           "Email", "Employee ID", "BRID", "Manager", "Team Leader", "Badge ID", "HR Ref", "Payroll No",
           "Date of Birth", "Mobile", "Phone", "employeeId", "Work Permit", "Maternity Leave"]
ALLOWED = ["Shift Code", "Team Code", "Skill Code", "Site Code", "Shift Pref", "Grid", "Hybrid Pattern", "Sussex Site",
           "Essex Hub", "Payments Queue", "Lead Time", "Leadership Programme", "Team Name", "Region", "Contact Centre",
           "Context", "Next Review", "Text Channel", "Hotel Team", "Account Type", "Cohort", "Vendor", "Queue Name",
           "Site Name", "Tenure Band"]


@pytest.mark.parametrize("col", REFUSED)
def test_personal_columns_are_refused(col):
    assert is_pii_column(col), col


@pytest.mark.parametrize("col", ALLOWED)
def test_operational_columns_are_allowed(col):
    assert not is_pii_column(col), col


def test_clean_extra_columns_checks_the_header_as_typed():
    ok, refused = clean_extra_columns(["Emp #", "Shift Code", "Known As", "Hybrid Pattern"])
    assert ok == ["Shift Code", "Hybrid Pattern"] and refused == ["Emp #", "Known As"]


def test_new_keys_expire_after_a_year_by_default(env):
    r = make_key(env, ["fte_demand"], ["Retail"], name="default expiry")
    assert r.status_code == 200, r.text
    exp = dt.datetime.fromisoformat(r.json()["key"]["expires_at"])
    assert 364 <= (exp - dt.datetime.now(dt.timezone.utc)).days <= 365
    r = env.c.post("/api/integrations/keys", headers=TADMIN, json={"name": "no expiry", "kinds": ["fte_demand"],
                                                                   "business_areas": ["Retail"], "expires_days": "never"})
    assert r.status_code == 200 and r.json()["key"]["expires_at"] is None


def test_deactivating_a_key_creator_reports_and_flags_the_keys(env):
    creator = as_("int-keymaker", ["capacity.admin"], tid="org-a")
    assert env.c.get("/api/user", headers=creator).status_code == 200
    r = env.c.post("/api/integrations/keys", headers=creator, json={"name": "etl nightly", "kinds": ["fte_demand"],
                                                                    "business_areas": ["*"]})
    assert r.status_code == 200, r.text
    uid = env.c.get("/api/user", headers=creator).json()["key"]
    d = env.c.post("/api/admin/users/deactivate", headers=TADMIN, json={"id": uid})
    assert d.status_code == 200, d.text
    assert [k["name"] for k in d.json()["active_api_keys"]] == ["etl nightly"]
    assert make_key(env, ["fte_demand"], ["Retail"], name="creator active").status_code == 200
    keys = {k["name"]: k for k in env.c.get("/api/integrations/keys", headers=TADMIN).json()["keys"]}
    assert keys["etl nightly"]["creator_inactive"] is True and keys["etl nightly"]["status"] == "active"
    assert keys["creator active"]["creator_inactive"] is False
