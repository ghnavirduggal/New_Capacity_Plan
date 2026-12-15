"""Per-business-area read rules applied inside tenant-wide documents.

Business-area keyed datasets are filtered by RLS (migration 005). Some
tenant-wide datasets (shift schedule, headcount file, shrinkage, attrition,
new-hire register) are stored as ONE document whose rows carry a business area
column; plans need the whole document to calculate, so these rules are applied
by the API when such rows are returned to a person:

* rows tagged with a business area the caller holds no role in are left out;
* for callers without planner rights in the row's business area (viewers,
  recruiters) every column is blanked unless it is on an ALLOW-LIST: the fields
  the calculation and the organisation hierarchy use (ROSTER_SAFE_FIELDS, date
  columns of a shift schedule) plus extra columns a tenant administrator made
  visible (tenant setting "viewer_columns", Settings › People & access). Unknown
  columns from HR/WFM extracts (employee numbers, payroll ids, national ids,
  logins, ...) are therefore hidden by default. The same rule is used by the
  roster/headcount API, the plan roster table and Excel export, change history
  and baselines (round-3 review RA-13; the older deny-list below is only used to
  refuse personal-detail columns as "extra visible" columns).
Colleague (app user) names are not personal details in this sense: they are shown
to anyone who can read the plan (approver, owner, note authors), never their e-mail.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .security import _ROLE_RANK, ROLE_PLANNER, ROLE_VIEWER, Principal

# Normalised column names (lower case, letters and digits only) holding personal details.
PII_EXACT = {
    "name", "fullname", "firstname", "lastname", "surname", "employeename", "agentname", "agent", "employee",
    "employeeid", "empid", "staffid", "agentid", "teammanager", "teamleader", "teamlead", "linemanager",
    "manager", "managername", "avp", "phone", "mobile",
}
PII_PARTS = ("brid", "email", "fullname", "managerbrid", "manager", "mgr", "supervisor", "lead", "reportsto", "tlname",
             "phone", "mobile", "address", "postcode", "zipcode", "birth", "nationalinsurance", "personal", "emergency",
             "contactno", "contactnumber", "nextofkin")
PII_EXTRA_EXACT = {"dob", "nino", "ssn", "nin", "tl", "coach", "buddy", "mentor", "age", "mail", "agegroup", "ageband"}

# Fields shown to readers without planner rights (normalised names): the ones the
# calculation and the organisation hierarchy use. Anything else is hidden.
ROSTER_SAFE_FIELDS = {
    # shift schedule (long form) and headcount hierarchy columns
    "date", "entry", "isleave", "country", "week", "level0", "level1", "level2", "level4", "level5", "level6",
    "hours", "ftpt", "ba", "interval", "time", "dateofjoining",
    "positiondescription", "positiongroup", "headcountoperationalstatusdescription", "employeegroupdescription",
    "currentorganisationunit", "currentorganisationunitdescription", "positionlocationcountry", "positionlocationcity",
    "positionlocationbuildingdescription", "ccid", "ccname", "classtype", "classlevel", "trainingweeks", "nestingweeks",
    # roster fields the calculation reads
    "role", "position", "jobrole", "ftptstatus", "ftpthours", "workstatus", "currentstatus", "status", "classref",
    "classreference", "emptype", "businessarea", "bizarea", "subbusinessarea", "subbizarea", "program", "journey",
    "level3", "lob", "channel", "site", "location", "hiredate", "dateofjoining", "doj", "joiningdate", "trainingstart",
    "trainingend", "nestingstart", "nestingend", "productionstart", "terminatedate", "terminationdate", "exitdate",
    "loadate", "backfromloadate", "weeklyhours", "contractedhours", "fte", "skill", "skills", "language", "shift",
}


# Plain-language summary of ROSTER_SAFE_FIELDS for the Settings page.
BUILT_IN_VISIBLE = [
    "Role / position", "FT/PT status and hours", "Work status and current status", "Class reference",
    "Business area, sub business area, journey, LOB, channel, program", "Site, location, country",
    "Hire, training, nesting, production, leave-of-absence and termination dates",
    "Weekly / contracted hours and FTE", "Skills, language and shift", "Shift schedule dates and entries",
    "Organisation levels, position, organisation unit and cost centre",
]

# Tenant setting (dataset kind, scope 'global': tenant admins write, everyone reads).
VIEWER_COLUMNS_KIND = "viewer_columns"
MAX_EXTRA_COLUMNS = 100

# Shift-schedule column headers are dates: 2026-01-05, 05/01/2026, 5.1.26 (optionally with a time).
_DATE_KEY = re.compile(r"^\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})([ T]\d{1,2}:\d{2}(:\d{2})?)?\s*$")

HIDDEN = ""


def is_visible_column(key: Any, extra: frozenset[str] | set[str] = frozenset()) -> bool:
    """May a reader without planner rights see this column? (allow-list)"""
    if _DATE_KEY.match(str(key or "")):
        return True
    k = _norm(key)
    return bool(k) and (k in ROSTER_SAFE_FIELDS or (k in extra and not is_pii_column(k)))


def is_safe_roster_field(key: Any, extra: frozenset[str] | set[str] = frozenset()) -> bool:
    return is_visible_column(key, extra)


def clean_extra_columns(cols: Any) -> tuple[list[str], list[str]]:
    """Tenant-admin input -> (accepted column names, refused personal-detail names)."""
    if not isinstance(cols, list):
        return [], []
    ok: list[str] = []
    refused: list[str] = []
    seen: set[str] = set()
    for c in cols:
        name = str(c or "").strip()[:200]
        k = _norm(name)
        if not k or k in seen:
            continue
        seen.add(k)
        (refused if is_pii_column(k) else ok).append(name)
    return ok, refused


def tenant_visible_columns(db: Any) -> frozenset[str]:
    """Extra columns a tenant admin made visible to viewers/recruiters (normalised), cached per request."""
    cached = getattr(db, "_visible_columns", None)
    if cached is None:
        from .store import ds_get_obj

        cols = ds_get_obj(db, VIEWER_COLUMNS_KIND, "global").get("columns")
        cached = frozenset(_norm(c) for c in clean_extra_columns(cols)[0])
        try:
            db._visible_columns = cached
        except AttributeError:  # pragma: no cover - plain objects in tests
            pass
    return cached


def _norm(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").lower())


# Identifiers and special-category data can never be made visible to viewers (review
# RA5-2): employee / payroll / personnel numbers, logins, national ids, passports, pay,
# and protected characteristics. Built-in fields (cost centre id, class reference) stay.
ID_SUFFIXES = ("id", "no", "nr", "number", "num", "ref", "code")
SENSITIVE_PARTS = ("payroll", "personnel", "login", "username", "userid", "windows", "national", "passport", "ssn",
                   "taxid", "nino", "salary", "wage", "pay", "gender", "sex", "ethnic", "race", "religio", "disab",
                   "health", "medical", "sickness", "marital", "orientation", "pronoun", "visa", "iban", "bank")


def is_pii_column(key: Any) -> bool:
    k = _norm(key)
    if k in PII_EXACT or k in PII_EXTRA_EXACT or any(p in k for p in PII_PARTS):
        return True
    if k in ROSTER_SAFE_FIELDS:
        return False
    return any(p in k for p in SENSITIVE_PARTS) or k.endswith(ID_SUFFIXES)


class Access:
    """What the caller may see, from the verified token roles (same source as the
    database memberships, which are synced from them on every request)."""

    def __init__(self, principal: Principal, extra_visible: frozenset[str] = frozenset()):
        self.extra_visible = extra_visible   # tenant-admin "visible to viewers" columns (normalised)
        self.by_ba: dict[str, int] = {}
        self.all_rank = 0
        for r in principal.roles:
            base, _, ba = r.partition("@")
            rank = _ROLE_RANK.get(base, 0)
            if not ba or ba == "*":
                self.all_rank = max(self.all_rank, rank)
            else:
                key = ba.strip().lower()
                self.by_ba[key] = max(self.by_ba.get(key, 0), rank)

    def rank(self, ba: Any) -> int:
        b = str(ba or "").strip().lower()
        return max(self.all_rank, self.by_ba.get(b, 0))

    def best_rank(self) -> int:
        return max([self.all_rank, *self.by_ba.values()])

    def can_read_ba(self, ba: Any) -> bool:
        """Untagged rows (blank or "All") belong to every business area."""
        if _untagged(ba):
            return self.best_rank() >= _ROLE_RANK[ROLE_VIEWER]
        return self.rank(ba) >= _ROLE_RANK[ROLE_VIEWER]

    def can_see_pii(self, ba: Any) -> bool:
        if _untagged(ba):
            return self.best_rank() >= _ROLE_RANK[ROLE_PLANNER]
        return self.rank(ba) >= _ROLE_RANK[ROLE_PLANNER]


def _untagged(ba: Any) -> bool:
    return str(ba or "").strip().lower() in ("", "all", "*")


def access(principal: Principal) -> Access:
    """Access without the tenant's extra visible columns (strict allow-list)."""
    return Access(principal)


def access_for(db: Any) -> Access:
    """Access for the request's principal, including the tenant's extra visible columns."""
    return Access(db.principal, tenant_visible_columns(db))


def mask_row(row: dict, extra: frozenset[str] | set[str] = frozenset()) -> dict:
    """Blank every non-allow-listed value (for readers without planner rights)."""
    return {k: (v if v in (None, "") or is_visible_column(k, extra) else HIDDEN) for k, v in row.items()}


def visible_rows(rows: Iterable[Any], acc: Access, ba_fields: tuple[str, ...], mask: bool = True) -> tuple[list[dict], bool]:
    """Rows of a tenant-wide document the caller may see; returns (rows, pii_hidden)."""
    out: list[dict] = []
    hidden = False
    for r in rows:
        if not isinstance(r, dict):
            continue
        ba = next((r.get(f) for f in ba_fields if str(r.get(f) or "").strip()), "")
        if not acc.can_read_ba(ba):
            continue
        if mask and not acc.can_see_pii(ba):
            masked = mask_row(r, acc.extra_visible)
            hidden = hidden or masked != r
            r = masked
        out.append(r)
    return out, hidden
