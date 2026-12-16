"""Who may lend people to whom (one rule for the cost optimiser and Preview Rebalance,
review RB5-2).

Default: the same LOB / channel AND the same site. A Cross-skill group setting puts the
team in that named group instead, whatever its site or country (teams sharing the group
lend to each other). ``cross_site`` (the Optimise / Rebalance toggle) drops the site from
the default, so same-channel teams at other sites may lend too.
"""

from __future__ import annotations
from ..scope import name_key


def lending_group(plan: dict, s_now: dict, cross_site: bool) -> tuple[str, str]:
    """(group key, label). Teams lend only to teams with the same key."""
    named = str(s_now.get("cross_skill_group") or "").strip()
    channel = str(plan.get("channel") or "").strip()
    site = str(plan.get("site") or "").strip()
    if named:
        return f"group:{name_key(named)}", named
    if cross_site:
        return f"channel:{name_key(channel)}", f"{channel} (channel, any site)"
    return f"channel:{name_key(channel)}|site:{name_key(site)}", f"{channel} at {site or 'no site'} (channel and site)"
