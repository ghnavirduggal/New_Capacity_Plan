"""Per-business-area read rules applied inside tenant-wide documents.

Business-area keyed datasets are filtered by RLS (migration 005). Some
tenant-wide datasets (shift schedule, headcount file, shrinkage, attrition,
new-hire register) are stored as ONE document whose rows carry a business area
column; plans need the whole document to calculate, so these rules are applied
by the API when such rows are returned to a person:

* rows tagged with a business area the caller holds no role in are left out;
* personal details (names, employee ids, managers, e-mail) are blanked unless
  the caller has planner rights in the row's business area.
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
PII_PARTS = ("brid", "email", "fullname", "managerbrid")
HIDDEN = ""


def _norm(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").lower())


def is_pii_column(key: Any) -> bool:
    k = _norm(key)
    return k in PII_EXACT or any(p in k for p in PII_PARTS)


class Access:
    """What the caller may see, from the verified token roles (same source as the
    database memberships, which are synced from them on every request)."""

    def __init__(self, principal: Principal):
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
    return Access(principal)


def mask_row(row: dict) -> dict:
    return {k: (HIDDEN if is_pii_column(k) and v not in (None, "") else v) for k, v in row.items()}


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
            masked = mask_row(r)
            hidden = hidden or masked != r
            r = masked
        out.append(r)
    return out, hidden
