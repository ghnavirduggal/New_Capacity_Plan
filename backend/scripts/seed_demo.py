"""Seed a small demo plan through the API (local stacks and CI page checks).

    python scripts/seed_demo.py --api http://localhost:8000

Only for an API running with sign-in disabled (development): it creates one FTE Demand
plan with eight weeks of demand and a 40-agent roster, so the workspace, roll-up, Ops and
plan pages have something to show. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request


def _post(api: str, path: str, body: dict) -> dict:
    req = urllib.request.Request(api.rstrip("/") + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    # A local http URL checked in main(); nothing user-supplied reaches it.
    with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310
        return json.loads(r.read() or b"{}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    args = ap.parse_args()
    if not args.api.startswith(("http://localhost", "http://127.0.0.1")):
        print("seed_demo only talks to a local API", file=sys.stderr)
        return 2
    today = dt.date.today()
    mon = today - dt.timedelta(days=today.weekday())
    weeks = [(mon + dt.timedelta(weeks=i)).isoformat() for i in range(8)]
    scope = {"business_area": "Retail", "sub_business_area": "Cards", "channel": "Back Office", "site": "Glasgow"}
    plan = _post(args.api, "/api/planning/plan", {
        **{k: v for k, v in scope.items() if k != "channel"}, "channels": ["Back Office"], "location": "UK",
        "plan_name": "Demo plan", "plan_type": "FTE Demand Based", "start_week": weeks[0], "end_week": weeks[-1],
        "ft_weekly_hours": 40, "pt_weekly_hours": 20, "is_current": True, "confirm_demote": True})
    pid = plan["id"]
    _post(args.api, "/api/demand", {"scope": scope, "default_shrinkage_pct": 30,
                                    "rows": [{"week": w, "productive_fte": 30 + 2 * i} for i, w in enumerate(weeks)]})
    _post(args.api, "/api/planning/plan/table", {"plan_id": pid, "name": "emp", "rows": [
        {"brid": f"D{i:03d}", "role": "Agent", "ftpt_status": "FT", "hire_date": "2024-01-08"} for i in range(40)]})
    _post(args.api, "/api/planning/plan/detail/compute", {"plan_id": pid, "grain": "week"})
    print(f"seeded plan {pid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
