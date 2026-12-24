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
  visible (tenant setting "viewer_columns", Admin › People & access). Unknown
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

from .security import _ROLE_RANK, ROLE_ADMIN, ROLE_PLANNER, ROLE_VIEWER, Principal
from .scope import ba_of, canonical_columns, header_key, name_key  # noqa: F401 (re-exported)


def is_tenant_admin(db: Any) -> bool:
    """Whether the signed-in user is a tenant administrator (the database's rule)."""
    row = db.one("SELECT app.is_tenant_admin() AS ok")
    return bool(row and row["ok"])


# Normalised column names (lower case, letters and digits only) holding personal details.
PII_EXACT = {
    "name", "fullname", "firstname", "lastname", "surname", "employeename", "agentname", "agent", "employee",
    "employeeid", "empid", "staffid", "agentid", "teammanager", "teamleader", "teamlead", "linemanager",
    "manager", "managername", "avp", "phone", "mobile",
}
# Parts refused wherever they appear in a header (shorter ones, "brid", "manager", "mgr",
# "lead", are matched as whole words: review RA6-4).
PII_PARTS_LONG = ("email", "fullname", "managerbrid", "managername", "linemanager", "supervisor", "reportsto", "tlname",
                  "teamlead", "teamleader", "address", "postcode", "zipcode", "birth", "nationalinsurance", "personal",
                  "emergency", "contactno", "contactnumber", "nextofkin", "phoneno", "phonenumber", "mobileno")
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
    "loadate", "backfromloadate", "transferdate", "transferreturndate", "promotiondate", "promotionstopdate",
    "oldbizarea", "oldsubbizarea", "oldlob", "oldsite", "oldclassref", "oldtrainingstart", "oldrole", "weeklyhours", "contractedhours", "fte", "skill", "skills", "language", "shift",
}


# Plain-language summary of ROSTER_SAFE_FIELDS for the Settings page.
BUILT_IN_VISIBLE = [
    "Role / position", "FT/PT status and hours", "Work status and current status", "Class reference",
    "Business area, sub business area, journey, LOB, channel, program", "Site, location, country",
    "Hire, training, nesting, production, leave-of-absence, transfer, promotion and termination dates",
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
    # The roster's real header is judged (review RA7-1), by the same rule as at save time:
    # "Lin E M Gr" saved as an extra column must not show the roster's "Line Mgr".
    return bool(k) and (k in ROSTER_SAFE_FIELDS or (k in extra and admin_column_allowed(key)))


def clean_extra_columns(cols: Any) -> tuple[list[str], list[str]]:
    """Tenant-admin input -> (accepted column names, refused names)."""
    ok, personal, unknown = sort_extra_columns(cols)
    return ok, personal + unknown


def sort_extra_columns(cols: Any) -> tuple[list[str], list[str], list[str]]:
    """Tenant-admin input -> (accepted, refused as personal details, refused as not a known work attribute)."""
    if not isinstance(cols, list):
        return [], [], []
    ok: list[str] = []
    personal: list[str] = []
    unknown: list[str] = []
    seen: set[str] = set()
    for c in cols:
        name = str(c or "").strip()[:200]
        k = _norm(name)
        if not k or k in seen:
            continue
        seen.add(k)
        if is_pii_column(name):                    # words of the header as typed (RA6-4)
            personal.append(name)
        elif not admin_column_allowed(name):
            unknown.append(name)
        else:
            ok.append(name)
    return ok, personal, unknown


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
    return header_key(key)       # the one header rule (scope.header_key)


# Identifiers and special-category data can never be made visible to viewers (review
# RA5-2): employee / payroll / personnel numbers, logins, national ids, passports, pay,
# and protected characteristics. Built-in fields (cost centre id, class reference) stay.
#
# Matched on WORDS of the header (review RA6-4): substrings refused "Sussex Site" (sex),
# "Hybrid Pattern" (brid), "Shift Code" and "Grid", and missed "Emp #", "UPN", "Tel",
# "Known As", union membership and criminal records.
ID_SUFFIXES = ("id", "no", "nr", "number", "num", "ref", "code", "#")
PERSON_WORDS = {"emp", "employee", "staff", "agent", "person", "personnel", "user", "payroll", "hr", "worker",
                "associate", "colleague", "badge", "clock", "pin"}
# Long, unambiguous parts: refused wherever they appear in the joined header.
SENSITIVE_PARTS = ("payroll", "personnel", "login", "username", "userid", "national", "passport", "taxid", "salary",
                   "ethnic", "religio", "disab", "medical", "sickness", "marital", "orientation", "pronoun", "iban",
                   "principalname", "samaccount", "criminal", "conviction", "righttowork", "workpermit", "immigration",
                   "citizenship", "maternity", "paternity", "pregnan", "disciplinary", "grievance", "pension",
                   "compensation", "telephone", "landline", "knownas", "forename", "givenname", "preferredname",
                   "displayname", "staffname", "nickname", "licenceplate", "licenseplate", "numberplate", "carreg",
                   "tradeunion", "unionmember", "bankaccount", "sortcode", "dateofbirth")
# Short words: refused only as a whole word of the header.
SENSITIVE_WORDS = {"upn", "sam", "ssn", "nino", "nin", "dob", "age", "gender", "sex", "race", "religion", "ethnicity",
                   "pay", "wage", "wages", "bonus", "salary", "visa", "bank", "iban", "tel", "ext", "extension", "phone",
                   "mobile", "email", "mail", "boss", "manager", "mgr", "supervisor", "brid", "union", "dbs", "sick",
                   "health", "medical", "vehicle", "windows", "nationality", "birthday",
                   # round 8 (RA8-4): contact-centre agent words, identity / telephony platforms,
                   # national ids, home address, family, age, health and access cards
                   "advisor", "adviser", "advisors", "rep", "csr", "operator", "okta", "aad", "azure", "slack",
                   "salesforce", "five9", "talkdesk", "zendesk", "workstation", "initials", "maiden", "middle",
                   "family", "surname", "social", "sin", "aadhaar", "pan", "uan", "pf", "cpf", "dni", "nif", "pesel",
                   "nric", "tfn", "bsn", "tax", "zip", "postal", "street", "house", "town", "nok", "kin", "spouse",
                   "partner", "dependant", "dependants", "dependent", "dependents", "guardian", "children", "carer",
                   "card", "badge", "old", "fit", "principal", "coach", "buddy", "mentor", "trainer", "alias",
                   "handle", "nick", "callsign", "payslip"}
ACCOUNT_WORDS = {"domain", "ad", "network", "windows", "genesys", "avaya", "login", "user", "system", "dialler", "dialer"}


def _words(key: Any) -> list[str]:
    raw = str(key or "")
    raw = re.sub(r"([a-z])([A-Z])", r"\1 \2", raw).replace("#", " # ")
    return [w for w in re.split(r"[^A-Za-z0-9#]+", raw.lower()) if w]


# The same header squashed to letters and digits (review RA7-1): one-word HR-system
# exports ("EMPLID", "PERNR", "BADGEID", "NINUMBER") and re-spaced headers ("Lin E M Gr",
# "Bad Ge Id") are refused by the form the read path matches on, not only by their words.
ID_TAILS = frozenset({"name", "id", "no", "nr", "num", "number", "ref", "code", "#"})
ID_HEADS = PERSON_WORDS | ACCOUNT_WORDS | {"e", "ee", "empl", "ni", "nat", "pers", "hris", "ps", "sap", "lan", "nt",
                                           "racf", "soe", "ww", "workday", "oracle", "kronos", "nice", "verint"}
HR_SYSTEM_KEYS = {"pernr", "emplid", "eeid", "ninumber", "wwid", "soeid", "racfid", "lanid", "ntid", "ntlogin", "adid",
                  "psid", "hrisid"}
SQUASHED_TAILS = ("mgr", "manager", "supervisor", "boss", "leader", "lead")
SQUASHED_HEADS = ("pay", "salary", "wage", "gender", "dob", "email", "phone", "mobile", "upn")


def _squashed_pii(k: str) -> bool:
    if k in HR_SYSTEM_KEYS:
        return True
    if any(k.endswith(t) and k[: -len(t)] in ID_HEADS for t in ID_TAILS):
        return True
    if k.endswith(SQUASHED_TAILS):
        return True
    if k.startswith(SQUASHED_HEADS) and not k.startswith("payment"):
        return True
    if k.endswith("account") and k[: -len("account")] in ACCOUNT_WORDS:     # "ADAccount"
        return True
    return "account" in k and any(k.startswith(w) for w in ACCOUNT_WORDS if len(w) > 2)


def is_pii_column(key: Any) -> bool:
    """Personal detail, judged on the header's words AND on its squashed form (RA6-4,
    RA7-1). Used at save (clean_extra_columns) and at read (is_visible_column) alike."""
    if _word_pii(key):
        return True
    k = _norm(key)
    if not k or k in ROSTER_SAFE_FIELDS:
        return False
    return _squashed_pii(k) or _word_pii(k) or ("#" in str(key or "") and k in PERSON_WORDS)


def _word_pii(key: Any) -> bool:
    k = _norm(key)
    if k in PII_EXACT or k in PII_EXTRA_EXACT or any(p in k for p in PII_PARTS_LONG):
        return True
    if k in ROSTER_SAFE_FIELDS:
        return False
    words = _words(key)
    joins = {a + b for a, b in zip(words, words[1:])}
    if any(p in k for p in SENSITIVE_PARTS) or set(words) & SENSITIVE_WORDS or joins & (PII_EXACT | PII_EXTRA_EXACT):
        return True
    if "account" in words and set(words) & ACCOUNT_WORDS:
        return True
    # An identifier of a person: "Emp #", "Staff No", "Badge ID", "HR Ref" (not "Shift Code").
    if words and words[-1] in ID_SUFFIXES and (set(words[:-1]) & PERSON_WORDS or len(words) == 1):
        return True
    return k in {"employeeno", "employeenumber", "empno", "staffno", "staffnumber", "agentno", "payrollno"}


# Review RA8-4: the columns a tenant admin adds for viewers are judged by an ALLOW-LIST
# of work-attribute words, like the built-in fields, instead of only a growing list of
# personal words (RA5-2 -> RA6-4 -> RA7-1 each found new person words). A column is
# accepted only if every word of its header is in this vocabulary (or a number) AND
# is_pii_column does not refuse it. Unusual non-personal headers ("Floor Plan") are
# refused until their words are added here; planners still see them.
VIEWER_COLUMN_WORDS = frozenset({
    # organisation and work entities
    "site", "shift", "skill", "skills", "skillset", "team", "queue", "class", "cost", "centre", "center", "cc",
    "campaign", "position", "org", "organisation", "organization", "unit", "requisition", "req", "job", "grade",
    "location", "region", "area", "zone", "country", "city", "state", "language", "languages", "lob", "channel",
    "program", "programme", "project", "wave", "batch", "cohort", "vendor", "agency", "contract", "department",
    "dept", "function", "product", "brand", "segment", "journey", "division", "pod", "squad", "tier", "group",
    "desk", "client", "line", "business", "media", "licence", "license", "seat", "rota", "pattern", "floor",
    "building", "bay", "hub", "grid", "service", "escalation", "routing", "profile", "account", "portfolio", "market",
    "sub", "role", "level", "band", "category", "type", "kind", "mode", "model", "format",
    # work attributes and periods
    "name", "code", "id", "no", "number", "ref", "status", "flag", "indicator", "months", "weeks", "days", "hours",
    "start", "end", "month", "week", "day", "date", "year", "quarter", "tenure", "proficiency", "training", "nesting",
    "break", "breaks", "lunch", "ratio", "target", "capacity", "count", "headcount", "fte", "percent",
    "pct", "rate", "split", "mix", "priority", "sla", "handling", "contact", "contacts", "work", "working", "worker",
    "from", "home", "remote", "hybrid", "office", "onsite", "offshore", "nearshore", "lead", "time", "notice",
    "period", "payments", "inbound", "outbound", "voice", "chat", "back", "front", "text", "review",
    "next", "last", "current", "previous", "planned", "actual", "forecast", "budget", "set", "pref",
    "preference", "eligible", "eligibility", "certified", "certification", "accreditation",
    "of", "and", "or", "the", "in", "per", "to", "by", "s",
})


def admin_column_allowed(key: Any) -> bool:
    """May a tenant admin make this column visible to viewers? The ONE rule used when the
    list is saved (sort_extra_columns) and when rows are read (is_visible_column).

    Judged by the SET of words, not their positions (RA11-1 / RA11-3: every positional rule was
    bypassed by reordering, brackets or a plural: "Contact (Home)", "Line - Work", "Contact(s)",
    "Lead (Team)", "City (Home)")."""
    # "(s)" and "'s" are not words: "Contact(s)" is judged as "Contact".
    words = [w for w in _words(key) if w != "s"]
    # "#" reads as "number" ("Desk #" like "Desk No"); a person's number ("Emp #") is refused by
    # is_pii_column, and a header needs at least one real word.
    named = [w for w in words if w != "#"]
    if not named or is_pii_column(key) or not all(w in VIEWER_COLUMN_WORDS or w.isdigit() for w in named):
        return False
    # An identifier word ("ID", "Name", "Number", "#") is allowed only right after a word naming a
    # thing of the organisation ("Site Code", "Desk #", "Class Reference"), never after a
    # person-ish word ("Home Number", "Lead ID", "Account Number", "Contact Name") or at the start.
    for i, w in enumerate(words):
        if w in ID_TAILS and (i == 0 or words[i - 1] not in ENTITY_HEADS):
            return False
    core = [w for w in named if not w.isdigit()]
    # "Home" with a place word anywhere is an address ("Home City", "City (Home)", "Region - Home").
    if "home" in core and set(core) & HOME_PLACES_ANY:
        return False
    # A means-of-contact or leadership word is allowed only inside a listed work phrase, in any
    # position ("Contact Type", "Line of Business", "Service Line", "Lead Time", "Client Account").
    for i, w in enumerate(core):
        if w not in GUARDED_WORDS:
            continue
        nxt = core[i + 1] if i + 1 < len(core) else None
        prv = core[i - 1] if i else None
        ok = nxt in GUARDED_NEXT_OK.get(w, ()) or prv in GUARDED_PREV_OK.get(w, ())
        if w in ("line", "lines") and nxt == "of":
            ok = (core[i + 2] if i + 2 < len(core) else None) == "business"   # "Line of Business" only
        if not ok:
            return False
    return True


# Words that name a person's phone, e-mail, account or manager unless inside a work phrase.
GUARDED_NEXT_OK = {   # guarded word -> words allowed right AFTER it
    "contact": frozenset({"type", "reason", "centre", "center", "rate", "per", "mix", "split", "ratio", "count", "target",
                          "channel", "handling"}),
    "contacts": frozenset({"per", "count", "target", "forecast", "actual"}),
    "line": frozenset({"of"}), "lines": frozenset({"of"}),
    "account": frozenset({"type", "tier", "category", "segment"}),
    "lead": frozenset({"time", "ratio", "count"}), "leader": frozenset({"board"}),
}
GUARDED_PREV_OK = {   # guarded word -> words allowed right BEFORE it
    "line": frozenset({"service", "product"}), "lines": frozenset({"service", "product"}),
    "account": frozenset({"client", "portfolio"}),
}
GUARDED_WORDS = frozenset(GUARDED_NEXT_OK) | frozenset(GUARDED_PREV_OK)


HOME_PLACES_ANY = frozenset({"location", "city", "state", "region", "country", "area", "zone", "address", "town",
                             "postcode", "building"})
# Never a word a PERSON can own (deliberately left out: "business", "contract" and "service",
# RA10-1: "Business Number", "Contract Number"; "escalation" and "routing", RA11-3: "Escalation
# Number" is a person's phone, "Routing Number" a bank account). tests/test_viewer_column_words.py
# pins these exclusions.
ENTITY_HEADS = frozenset({
    "site", "shift", "skill", "skillset", "team", "queue", "class", "cost", "centre", "center", "cc", "campaign",
    "position", "org", "organisation", "organization", "unit", "requisition", "req", "job", "grade", "location", "region",
    "area", "zone", "country", "city", "state", "language", "lob", "channel", "program", "programme", "project", "wave",
    "batch", "cohort", "vendor", "agency", "department", "dept", "function", "product", "brand", "segment",
    "journey", "division", "pod", "squad", "tier", "group", "desk", "client", "seat", "rota", "pattern",
    "floor", "building", "bay", "hub", "grid", "portfolio", "market", "role", "level",
    "band", "category", "type", "media", "status",
})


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
                key = name_key(ba)
                self.by_ba[key] = max(self.by_ba.get(key, 0), rank)

    def rank(self, ba: Any) -> int:
        b = name_key(ba)
        return max(self.all_rank, self.by_ba.get(b, 0))

    def best_rank(self) -> int:
        return max([self.all_rank, *self.by_ba.values()])

    def can_read_ba(self, ba: Any) -> bool:
        """Untagged rows (blank or "All") belong to every business area."""
        if _untagged(ba):
            return self.best_rank() >= _ROLE_RANK[ROLE_VIEWER]
        return self.rank(ba) >= _ROLE_RANK[ROLE_VIEWER]

    def can_read_all(self) -> bool:
        """Reader of every business area (an organisation-wide viewer role or higher)."""
        return self.all_rank >= _ROLE_RANK[ROLE_VIEWER]

    def can_see_pii(self, ba: Any) -> bool:
        """Personal details of a row naming no business area: tenant admins only (RA11-4
        decision), since such a row may belong to any area."""
        if _untagged(ba):
            return self.all_rank >= _ROLE_RANK[ROLE_ADMIN]
        return self.rank(ba) >= _ROLE_RANK[ROLE_PLANNER]


def _untagged(ba: Any) -> bool:
    return name_key(ba) in ("", "all", "*")


def planner_areas(principal: Principal) -> list[str]:
    """The business areas the caller's own roles let them plan in, by name (organisation-wide
    roles name none). Offered even while an area has no plans or headcount yet."""
    out = []
    for r in principal.roles:
        base, _, ba = r.partition("@")
        if ba and ba != "*" and _ROLE_RANK.get(base, 0) >= _ROLE_RANK[ROLE_PLANNER]:
            out.append(" ".join(ba.split()))
    return sorted(out)


def access(principal: Principal) -> Access:
    """Access without the tenant's extra visible columns (strict allow-list)."""
    return Access(principal)


def access_for(db: Any) -> Access:
    """Access for the request's principal, including the tenant's extra visible columns."""
    return Access(db.principal, tenant_visible_columns(db))


# Values that read as an address or a contact (review RA12-7, decision: every round found new
# header synonyms for an address: "Remote City", "Worker Location"). In a column a tenant admin
# added to the viewer list, such a value is hidden whatever the header says.
_CONTACT_VALUE = re.compile(
    r"[^\s@]+@[^\s@]+\.[a-z]{2,}"                                    # e-mail
    # Phone: international (+...), a national trunk 0, or (ddd) ddd-dddd / ddd-ddd-dddd; never a
    # bare run of digits, so dates, times and work codes stay visible (review on #141).
    r"|(?:\+|\b0)\d(?:[\s().-]{0,2}\d){8,}"
    r"|\(\d{3}\)\s*\d{3}[\s.-]?\d{4}\b|\b\d{3}[\s.-]\d{3}[\s.-]\d{4}\b"
    r"|\b[a-z]{1,2}\d[a-z\d]?\s*\d[a-z]{2}\b"                           # UK postcode
    r"|\b[a-z]{2}\s+\d{5}(?:-\d{4})?\b|\b\d{5}-\d{4}\b"                  # US state + ZIP, or ZIP+4
    r"|\b\d+[a-z]?\s+(?:[a-z]+\s+){0,3}(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|close|way|court|ct|"
    r"place|pl|crescent|terrace|boulevard|blvd|gardens|grove|square|sq|row|hill|park)\b",  # house number + street
    re.I)


def looks_like_contact(value: Any) -> bool:
    """Does a value read as an e-mail, phone number, postcode or street address?"""
    return isinstance(value, str) and bool(_CONTACT_VALUE.search(value[:500]))


def column_value_visible(key: Any, value: Any, extra: frozenset[str] | set[str] = frozenset()) -> bool:
    """May a reader without planner rights see this value? Built-in work columns by header;
    admin-added columns by header AND value (RA12-7)."""
    if value in (None, "") or _DATE_KEY.match(str(key or "")):
        return True
    if not is_visible_column(key, extra):
        return False
    return _norm(key) in ROSTER_SAFE_FIELDS or not looks_like_contact(value)


def mask_row(row: dict, extra: frozenset[str] | set[str] = frozenset()) -> dict:
    """Blank every non-allow-listed value (for readers without planner rights)."""
    return {k: (v if column_value_visible(k, v, extra) else HIDDEN) for k, v in row.items()}


def row_ba(row: dict, ba_fields: Iterable[str]) -> Any:
    """The business area a row names: scope.ba_of, the ONE reading shared with the upload rule
    and the normalisers (review RA12-1: a second header rule here read "BusinessArea" as
    untagged). A row naming two different business areas is for readers of every area only."""
    ba, conflict = ba_of(row, ba_fields)
    return _CONFLICT if conflict else ba


# A row naming two different business areas (refused at upload since round 12; may exist in
# older files): no single area may read it, so only readers of every business area do.
_CONFLICT = "\x00two business areas"


def visible_rows(rows: Iterable[Any], acc: Access, ba_fields: tuple[str, ...], mask: bool = True) -> tuple[list[dict], bool]:
    """Rows of a tenant-wide document the caller may see; returns (rows, pii_hidden)."""
    out: list[dict] = []
    hidden = False
    for r in rows:
        if not isinstance(r, dict):
            continue
        ba = row_ba(r, ba_fields)
        if not acc.can_read_ba(ba):
            continue
        if mask and not acc.can_see_pii(ba):
            masked = mask_row(r, acc.extra_visible)
            hidden = hidden or masked != r
            r = masked
        out.append(r)
    return out, hidden
