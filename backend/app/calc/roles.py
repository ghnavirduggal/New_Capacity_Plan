"""The one rule for reading a roster's role and FT/PT status (review RB11-3, RB11-4).

Roles were matched by substring: any role containing the letters "tl" ("Settlements
Agent", "Seattle Agent", "Title Processor") or the word "manager" ("Case Manager") was a
team leader and added no supply, and any status starting with "p" ("Permanent",
"Probation") was part-time. Values are now read by whole words:

- team leader: "team leader", "team lead", "team manager", "teamleader", "TL", "supervisor";
- SME: "SME", "subject matter expert";
- support (not production supply, counted as Support HC): trainer, QA, quality, HR, WFM,
  workforce management, real time analyst, RTA, AVP, VP, vice president, director;
- anything else is an agent; a bare "manager" is an agent ("Case Manager").

Plural forms read as the singular ("Team Leaders", "TLs", "Trainers", review RB12-4).

The tenant's mapping is read at one date for every reader (review RB12-3): the later of
today and the plan's first day (``mapping_at``), so a mapping saved this week reaches a
plan that is already running, and the roster warning, the tenure suggestion, the baseline
and the calculation agree.

A tenant can map its own role names in Settings ("Role mapping"), which wins over the
words above. FT/PT: "PT", "P/T", "part time" are part-time, "FT", "F/T", "full time"
full-time; anything else is not recognised (counted as full-time, with a warning).
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Callable

AGENT, SME, TEAM_LEADER, SUPPORT = "agent", "sme", "team_leader", "support"
ROLE_CLASSES = (AGENT, SME, TEAM_LEADER, SUPPORT)
ROLE_CLASS_LABELS = {AGENT: "agent", SME: "SME", TEAM_LEADER: "team leader", SUPPORT: "support"}

_TL_PHRASES = ("team leader", "team lead", "team manager")
_TL_WORDS = frozenset({"tl", "supervisor", "supv", "teamleader", "teamlead"})
_SME_PHRASES = ("subject matter expert",)
_SME_WORDS = frozenset({"sme"})
_SUPPORT_PHRASES = ("vice president", "workforce management", "real time analyst", "realtime analyst")
_SUPPORT_WORDS = frozenset({"trainer", "qa", "quality", "hr", "wfm", "rta", "avp", "vp", "director"})


def _words(value: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _singular(tok: str) -> str:
    """"leaders" -> "leader", "tls" -> "tl"; short words and "-ss" words are kept."""
    if tok.endswith("s") and not tok.endswith("ss") and (len(tok) > 3 or tok in ("tls", "vps", "qas", "smes")):
        return tok[:-1]
    return tok


@lru_cache(maxsize=4096)
def _default_class(words: str) -> str:
    if not words:
        return AGENT
    words = " ".join(_singular(t) for t in words.split())
    padded, toks = f" {words} ", set(words.split())
    if toks & _TL_WORDS or any(f" {p} " in padded for p in _TL_PHRASES):
        return TEAM_LEADER
    if toks & _SME_WORDS or any(f" {p} " in padded for p in _SME_PHRASES):
        return SME
    if toks & _SUPPORT_WORDS or any(f" {p} " in padded for p in _SUPPORT_PHRASES):
        return SUPPORT
    return AGENT


def clean_mapping(mapping: Any) -> dict[str, str]:
    """A stored role mapping ({role name: class}) as compared: names by their words."""
    if not isinstance(mapping, dict):
        return {}
    return {_words(k): v for k, v in mapping.items() if _words(k) and v in ROLE_CLASSES}


def role_class(role: Any, mapping: dict[str, str] | None = None) -> str:
    """agent | sme | team_leader | support. ``mapping`` from clean_mapping."""
    w = _words(role)
    if mapping and w in mapping:
        return mapping[w]
    return _default_class(w)


def mapping_date(plan_start: Any, today: Any) -> Any:
    """The date a plan reads its Role mapping at: the later of today and its first day."""
    return max(today, plan_start) if plan_start else today


def mapping_at(settings_for: Callable[[Any], dict | None], plan_start: Any, today: Any) -> dict[str, str]:
    """The tenant's Role mapping (cleaned) as one plan reads it (review RB12-3: the engine read
    it at the plan's first day and the roster warning at today, so a mapping saved this week
    never reached a running plan and the warning disagreed with the calculation)."""
    return clean_mapping((settings_for(mapping_date(plan_start, today)) or {}).get("role_mapping"))


def classifier_at(settings_for: Callable[[Any], dict | None], plan_start: Any, today: Any) -> Callable[[Any], str]:
    m = mapping_at(settings_for, plan_start, today)
    return lambda role: role_class(role, m)


def is_agent(cls: str) -> bool:
    """Production staff: agents and SMEs (team leaders and support add no supply)."""
    return cls in (AGENT, SME)


_PT = frozenset({"pt", "part", "parttime"})
_FT = frozenset({"ft", "full", "fulltime"})


def ftpt_class(value: Any) -> str | None:
    """"ft" | "pt" | None (not recognised)."""
    s = re.sub(r"\b([pf])\s*/\s*t\b", r"\1t", str(value or "").lower())
    toks = set(re.findall(r"[a-z]+", s))
    pt, ft = bool(toks & _PT), bool(toks & _FT)
    if pt and not ft:
        return "pt"
    if ft and not pt:
        return "ft"
    return None


def validate_role_mapping(value: Any, stored: Any = None) -> list[str]:
    """``stored`` is the mapping saved before: its names never block another change."""
    if value in (None, "", {}):
        return []
    if not isinstance(value, dict):
        return ["role_mapping must map role names to agent, sme, team_leader or support"]
    if len(value) > 200:
        return ["role_mapping: at most 200 roles"]
    bad = [str(k)[:40] for k, v in value.items()
           if not isinstance(k, str) or not k.strip() or len(k) > 80 or v not in ROLE_CLASSES]
    if bad:
        return [f"role_mapping: each role (at most 80 characters) maps to one of {', '.join(ROLE_CLASSES)}"
                f" (check: {', '.join(bad[:5])})"]
    # Roles are read by their English words, so a name in another alphabet would match nothing.
    known = stored if isinstance(stored, dict) else {}
    other = [k[:40] for k in value if k not in known and any(c.isalpha() and not c.isascii() for c in k)]
    return [f"role_mapping: write role names in English letters (check: {', '.join(other[:5])})"] if other else []
