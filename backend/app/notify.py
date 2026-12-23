"""Notifications: queue (outbox), deliver (SMTP e-mail, Microsoft Teams webhook),
daily digests and alert notifications.

* Events are queued by app.notify() in the database, which picks the recipients
  (business-area admins for a submitted plan, the owner/submitter for a
  decision, tenant admins for a failed feed), applies each person's
  preferences, and never names a colleague to someone without planner rights in
  that business area. Queuing runs in a savepoint: a failure never breaks the
  action that caused it.
* The worker delivers pending messages with retries (exponential back-off,
  5 attempts), holds them during the recipient's quiet hours, and folds
  "digest" messages into one summary per person per day.
* Alerts are computed for each subscriber in THEIR row-level security context,
  so a message only mentions plans they can read; each alert is sent once per
  signature (it is sent again only when its key numbers change).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .crypto import SecretsUnavailable, vault_from
from .db import Db
from .security import Principal

log = logging.getLogger("capacity.notify")

EVENTS = {
    "plan_submitted": "A plan is submitted for your approval",
    "plan_decision": "Your plan is approved, rejected or edited after approval",
    "alert": "Alerts: shortfall, budget variance, hiring and data quality",
    "feed_failure": "A data feed fails (system administrators)",
}
CHANNELS = ("email", "teams")
TEAMS_PURPOSE = "teams-webhook"
MAX_ATTEMPTS = 5
TIMEZONES = ("Europe/London", "Asia/Kolkata", "UTC")


# ---------------------------------------------------------------------------- preferences

def default_prefs() -> dict:
    return {"events": {e: {c: False for c in CHANNELS} for e in EVENTS}, "mode": "immediate", "digest_hour": 8,
            "quiet_hours": {"enabled": False, "start": "20:00", "end": "07:00"}, "timezone": "Europe/London"}


def merged_prefs(stored: Any) -> dict:
    p = default_prefs()
    s = stored if isinstance(stored, dict) else {}
    # Malformed parts are ignored like mode / digest_hour (review RC6-8: a list or string
    # here made the save fail with 500).
    events = s.get("events") if isinstance(s.get("events"), dict) else {}
    for e in EVENTS:
        per = events.get(e) if isinstance(events.get(e), dict) else {}
        for c in CHANNELS:
            v = per.get(c)
            if isinstance(v, bool):
                p["events"][e][c] = v
    if s.get("mode") in ("immediate", "digest"):
        p["mode"] = s["mode"]
    if isinstance(s.get("digest_hour"), int) and not isinstance(s["digest_hour"], bool) and 0 <= s["digest_hour"] <= 23:
        p["digest_hour"] = s["digest_hour"]
    q = s.get("quiet_hours") if isinstance(s.get("quiet_hours"), dict) else {}
    p["quiet_hours"] = {"enabled": bool(q.get("enabled", False)), "start": _hhmm(q.get("start")) or "20:00", "end": _hhmm(q.get("end")) or "07:00"}
    if _zone(s.get("timezone")):
        p["timezone"] = s["timezone"]
    return p


def _hhmm(v: Any) -> str | None:
    s = str(v or "")
    if len(s) == 5 and s[2] == ":" and s[:2].isdigit() and s[3:].isdigit() and int(s[:2]) < 24 and int(s[3:]) < 60:
        return s
    return None


def _zone(name: Any) -> ZoneInfo | None:
    if not isinstance(name, str) or len(name) > 64:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC") if name == "UTC" else None


def local_now(prefs: dict, now: dt.datetime) -> dt.datetime:
    return now.astimezone(_zone(prefs.get("timezone")) or dt.timezone.utc)


def quiet_until(prefs: dict, now: dt.datetime) -> dt.datetime | None:
    """End of the recipient's quiet hours (UTC) if ``now`` falls inside them."""
    q = prefs.get("quiet_hours") or {}
    if not q.get("enabled"):
        return None
    loc = local_now(prefs, now)
    sh, sm = map(int, q["start"].split(":"))
    eh, em = map(int, q["end"].split(":"))
    cur = loc.hour * 60 + loc.minute
    start, end = sh * 60 + sm, eh * 60 + em
    if start == end:
        return None
    inside = start <= cur < end if start < end else (cur >= start or cur < end)
    if not inside:
        return None
    until = loc.replace(hour=eh, minute=em, second=0, microsecond=0)
    if until <= loc:
        until += dt.timedelta(days=1)
    return until.astimezone(dt.timezone.utc)


def digest_due(prefs: dict, last: dt.datetime | None, now: dt.datetime) -> bool:
    loc = local_now(prefs, now)
    if loc.hour < int(prefs.get("digest_hour", 8)):
        return False
    if last is None:
        return True
    return local_now(prefs, last).date() < loc.date()


# ---------------------------------------------------------------------------- queueing

def enqueue(db: Db, event: str, ba: str, min_role: str, users: list[str] | None, actor: str, subject: str, body: str,
            link: str, dedupe: str | None = None) -> int:
    row = db.one("SELECT app.notify(%s, %s, %s, %s::uuid[], %s, %s, %s, %s, %s) AS n",
                 (event, ba, min_role, users, actor, subject[:300], body[:8000], link[:500], dedupe))
    return int(row["n"]) if row else 0


def safe_enqueue(db: Db, *args: Any, **kw: Any) -> int:
    """Queue without ever failing the caller's action (savepoint + swallow)."""
    try:
        with db.conn.transaction():
            return enqueue(db, *args, **kw)
    except Exception as exc:  # noqa: BLE001
        log.warning("notification not queued: %s", type(exc).__name__)
        return 0


def _link(settings, path: str) -> str:
    base = getattr(settings, "app_base_url", "") or ""
    return f"{base}{path}"


def plan_event(db: Db, settings, plan: dict, action: str, note: str = "", submitted_by: str | None = None, change: str = "") -> int:
    """Queue messages for an approval-workflow action on ``plan``."""
    scope = " › ".join(x for x in (plan.get("business_area"), plan.get("sub_business_area"), plan.get("channel")) if x)
    name = plan.get("plan_name", "plan")
    link = _link(settings, f"/plan/{plan['id']}")
    note_txt = f"\nNote: {note[:300]}" if note else ""
    if action == "submit":
        return safe_enqueue(db, "plan_submitted", plan["business_area"], "capacity.admin", None, db.principal.name or "",
                            f"Plan awaiting your approval: {name}",
                            f"{{actor}} submitted the plan '{name}' ({scope}) for approval.{note_txt}", link, None)
    recipients = [u for u in {plan.get("created_by_id"), submitted_by} if u]
    if not recipients:
        return 0
    if action in ("approve", "reject"):
        verb = "approved" if action == "approve" else "rejected"
        return safe_enqueue(db, "plan_decision", plan["business_area"], "capacity.viewer", recipients, db.principal.name or "",
                            f"Plan {verb}: {name}", f"{{actor}} {verb} the plan '{name}' ({scope}).{note_txt}", link, None)
    if action == "edited":
        return safe_enqueue(db, "plan_decision", plan["business_area"], "capacity.viewer", recipients, db.principal.name or "",
                            f"Plan back in Draft after an edit: {name}",
                            f"{{actor}} changed the plan '{name}' ({scope}) after it was signed off ({change[:200]}). "
                            "It is back in Draft and needs to be submitted again.", link, None)
    return 0


def alert_subject(a: dict) -> str:
    if a.get("kind") == "shortfall" and a.get("week"):
        try:
            wk = dt.date.fromisoformat(a["week"])
            return f"{a['plan_name']} short by {a.get('value', 0):.0f} FTE from week {wk.isocalendar()[1]} ({wk.isoformat()})"
        except ValueError:
            pass
    return str(a.get("text") or a.get("kind"))[:300]


# ---------------------------------------------------------------------------- delivery

class DeliveryError(Exception):
    pass


_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def send_email(settings, to: str, subject: str, body: str, link: str) -> None:
    if not settings.smtp_host or not settings.smtp_from:
        raise DeliveryError("e-mail is not configured (SMTP_HOST / SMTP_FROM)")
    if not to or "@" not in to:
        raise DeliveryError("recipient has no e-mail address")
    if _CONTROL.search(to):
        raise DeliveryError("recipient e-mail address is not valid")
    msg = EmailMessage()
    # Headers refuse control characters (a \r used to raise outside DeliveryError, RA5-4).
    msg["From"], msg["To"], msg["Subject"] = settings.smtp_from, to, " ".join(_CONTROL.sub(" ", subject).split())[:300]
    msg.set_content(body + (f"\n\nOpen: {link}" if link else "") + "\n\nYou can change these e-mails in CAP-CONNECT"
                    " (Settings › My notifications).")
    ctx = ssl.create_default_context()
    try:
        if settings.smtp_tls == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout, context=ctx)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout)
        with server:
            if settings.smtp_tls == "starttls":
                server.starttls(context=ctx)
            if settings.smtp_username:
                if settings.smtp_tls == "none" and getattr(settings, "env", "production") != "development":
                    # Never send credentials in clear text (also refused at start-up, RA-12).
                    raise DeliveryError("SMTP credentials need SMTP_TLS=starttls or ssl")
                server.login(settings.smtp_username, settings.smtp_password or "")
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"SMTP: {type(exc).__name__}") from None


_MD_SPECIAL = re.compile(r"([\\`*_\[\]()#>~|<!])")
_MD_LIST = re.compile(r"^(\s*\d*)([-+.])(?=\s|$)", re.MULTILINE)   # "- x", "+ x", "1. x" ("1)" is escaped above)


def md_escape(value: str) -> str:
    """Plain text for an Adaptive Card TextBlock, which Teams renders as Markdown
    (RA5-9): backslash-escape the Markdown characters and leading list markers, so a
    plan name, note or actor name like "[sign in](https://evil.example/)" shows as typed
    instead of as a relabelled link. Our own messages use no Markdown."""
    return _MD_LIST.sub(lambda m: m.group(1) + "\\" + m.group(2), _MD_SPECIAL.sub(r"\\\1", value))


def teams_payload(subject: str, body: str, link: str) -> dict:
    """Adaptive Card message, accepted by Teams Workflows ("post to a chat or channel
    when a webhook request is received") and by incoming webhooks. All text is shown
    literally: user-provided parts are never interpreted as Markdown."""
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
        "body": [{"type": "TextBlock", "text": md_escape(subject), "weight": "Bolder", "wrap": True},
                 {"type": "TextBlock", "text": md_escape(body), "wrap": True}],
    }
    if link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open in CAP-CONNECT", "url": link}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                                                "content": card}]}


def send_teams(settings, url: str, subject: str, body: str, link: str) -> None:
    from .feeds import FetchError, http_request

    try:
        status, _ = http_request(url, settings, method="POST", headers={"Content-Type": "application/json"},
                                 body=json.dumps(teams_payload(subject, body, link)).encode(),
                                 allowed_hosts=settings.teams_allowed_hosts, max_bytes=64 * 1024,
                                 total_seconds=min(20.0, getattr(settings, "feeds_total_seconds", 20.0)))
    except FetchError as exc:
        raise DeliveryError(f"Teams: {exc}") from None
    if status >= 300:
        raise DeliveryError(f"Teams: HTTP {status}")


def deliver_pending(pool, settings, now: dt.datetime | None = None, limit: int = 100) -> dict[str, int]:
    now = now or dt.datetime.now(dt.timezone.utc)
    counts = {"sent": 0, "retry": 0, "failed": 0, "deferred": 0, "skipped": 0}
    with pool.connection() as conn:
        rows = conn.execute("SELECT * FROM app.worker_claim_outbox(%s, %s)", (limit, 300)).fetchall()
    vault = vault_from(settings)
    for m in rows:
        prefs = merged_prefs(m["prefs"])
        status, err, nxt = "sent", None, None
        hold = quiet_until(prefs, now)
        if hold:
            status, nxt = "pending", hold
            counts["deferred"] += 1
        else:
            try:
                if m["channel"] == "email":
                    send_email(settings, m["email"], m["subject"], m["body"], m["link"])
                else:
                    if not m["teams_webhook_enc"]:
                        raise DeliveryError("no Teams webhook set in your notification settings")
                    try:
                        url = vault.decrypt(m["teams_webhook_enc"], TEAMS_PURPOSE, str(m["tenant_id"]))
                    except SecretsUnavailable as exc:
                        raise DeliveryError(f"Teams webhook unavailable: {exc}") from None
                    send_teams(settings, url, m["subject"], m["body"], m["link"])
                counts["sent"] += 1
            except DeliveryError as exc:
                err = str(exc)
                if "not configured" in err or "no Teams webhook" in err or "no e-mail address" in err:
                    status = "skipped"
                    counts["skipped"] += 1
                elif m["attempts"] >= MAX_ATTEMPTS:
                    status = "failed"
                    counts["failed"] += 1
                else:
                    status, nxt = "pending", now + dt.timedelta(minutes=2 ** m["attempts"])
                    counts["retry"] += 1
                log.info("message %s %s: %s", m["id"], status, err)
            except Exception as exc:  # noqa: BLE001 - one bad message must not stop the batch (RA5-4)
                log.exception("message %s: unexpected error", m["id"])
                err = f"internal error: {type(exc).__name__}"
                if m["attempts"] >= MAX_ATTEMPTS:
                    status = "failed"
                    counts["failed"] += 1
                else:
                    status, nxt = "pending", now + dt.timedelta(minutes=2 ** m["attempts"])
                    counts["retry"] += 1
        with pool.connection() as conn:
            conn.execute("SELECT app.worker_finish_outbox(%s, %s, %s, %s)", (m["id"], status, err, nxt))
    return counts


# ---------------------------------------------------------------------------- digests

def compose_digest(items: list[dict], base_url: str) -> tuple[str, str]:
    approvals = [i for i in items if i["event_type"] == "plan_submitted"]
    decisions = [i for i in items if i["event_type"] == "plan_decision"]
    alerts = [i for i in items if i["event_type"] == "alert"]
    feeds = [i for i in items if i["event_type"] == "feed_failure"]
    parts = []
    if approvals:
        parts.append(f"{len(approvals)} plan{'s' if len(approvals) != 1 else ''} awaiting your approval")
    if decisions:
        parts.append(f"{len(decisions)} update{'s' if len(decisions) != 1 else ''} on your plans")
    parts += [a["subject"] for a in alerts[:3]]
    if len(alerts) > 3:
        parts.append(f"{len(alerts) - 3} more alert{'s' if len(alerts) - 3 != 1 else ''}")
    if feeds:
        parts.append(f"{len(feeds)} data feed failure{'s' if len(feeds) != 1 else ''}")
    subject = "; ".join(parts)[:280] or "Your CAP-CONNECT summary"
    lines = ["Your CAP-CONNECT daily summary", ""]
    for title, group in (("Awaiting your approval", approvals), ("Your plans", decisions), ("Alerts", alerts),
                         ("Data feeds", feeds)):
        if group:
            lines.append(f"{title}:")
            lines += [f"  - {g['subject']}" + (f"  {g['link']}" if g["link"] else "") for g in group[:30]]
            lines.append("")
    return subject, "\n".join(lines)[:8000]


def run_digests(pool, settings, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    sent = 0
    with pool.connection() as conn:
        users = conn.execute("SELECT * FROM app.worker_digest_users()").fetchall()
    for u in users:
        prefs = merged_prefs(u["prefs"])
        if not digest_due(prefs, u["last_digest_at"], now):
            continue
        with pool.connection() as conn:
            items = conn.execute("SELECT * FROM app.worker_take_digest(%s)", (u["user_id"],)).fetchall()
            for ch in CHANNELS:
                mine = [i for i in items if i["channel"] == ch]
                if mine:
                    subject, body = compose_digest(mine, settings.app_base_url)
                    conn.execute("SELECT app.worker_queue_digest(%s, %s, %s, %s, %s)",
                                 (u["user_id"], ch, subject, body, _link(settings, "/")))
                    sent += 1
    return sent


# ---------------------------------------------------------------------------- alerts

ALERT_SUMMARY_OVER = 5


def _queue_summary(db: Db, settings, user_id: str, active: list[dict]) -> int | None:
    """More than ALERT_SUMMARY_OVER new alerts for one person in one pass (typically just after
    opting in): one summary message, and the alerts are marked as sent so they are not sent one by
    one later (RC11-12: opting in queued 159 e-mails). Returns None when the alerts go one by one,
    else the number of messages queued (0 when the summary was already sent or no channel is on:
    the alerts are still not sent one by one, reviews on #124)."""
    keyed = [(a, f"alert:{a['id']}:{a['sig']}") for a in active]
    if len(keyed) <= ALERT_SUMMARY_OVER:
        return None
    seen = {r["dedupe_key"] for r in db.all("SELECT DISTINCT dedupe_key FROM app.notification_outbox"
                                            " WHERE user_id = %s::uuid AND dedupe_key = ANY(%s)",
                                            (user_id, [k for _a, k in keyed]))}
    new = [(a, k) for a, k in keyed if k not in seen]
    if len(new) <= ALERT_SUMMARY_OVER:
        return None
    try:
        # The summary and the handled marks commit together or not at all: a failure leaves both
        # undone, and the next pass tries again (no flood, no second summary).
        with db.conn.transaction():
            n = enqueue(db, "alert", "*", "capacity.viewer", [user_id], "", f"{len(new)} open alerts in CAP-CONNECT",
                        f"You have {len(new)} open alerts. Open the bell in CAP-CONNECT to see them all; from now on, "
                        "new alerts are sent one by one.", _link(settings, "/"), f"alert-summary:{len(new)}:{new[0][1]}")
            db.one("SELECT app.notify_mark_handled(%s::text[]) AS n", ([key for _a, key in new],))
        return n
    except Exception as exc:  # noqa: BLE001 - one person's summary never stops the others
        log.warning("alert summary not queued: %s", type(exc).__name__)
        return 0


def scan_alerts(pool, settings) -> int:
    """Queue new alerts for everyone who asked for alert notifications."""
    from .routers.alerts import compute_alerts, split_snoozed

    queued = 0
    with pool.connection() as conn:
        users = conn.execute("SELECT user_id FROM app.worker_alert_users(%s)", (settings.notify_alerts_every_minutes,)).fetchall()
    for u in users:
        try:
            with pool.connection() as conn:
                ctx = conn.execute("SELECT * FROM app.begin_worker_context(%s)", (u["user_id"],)).fetchone()
                principal = Principal(subject="worker", roles=frozenset(ctx["roles"]), issuer="worker", tenant_key=ctx["tenant_key"])
                tenant = conn.execute("SELECT app.current_tenant_id()::text AS t").fetchone()["t"]
                db = Db(conn, principal, str(u["user_id"]), tenant)
                active, _snoozed = split_snoozed(db, compute_alerts(db, {}))
                summary = _queue_summary(db, settings, str(u["user_id"]), active)
                if summary is not None:
                    queued += summary
                    continue
                for a in active:
                    href = "/new-hire" if a["kind"] == "achievement" else ("/settings#settings-uploads" if a["kind"] == "data_quality"
                                                                          else f"/plan/{a['plan_id']}")
                    queued += safe_enqueue(db, "alert", a.get("business_area") or "*", "capacity.viewer", [str(u["user_id"])], "",
                                           alert_subject(a), str(a.get("text") or ""), _link(settings, href),
                                           f"alert:{a['id']}:{a['sig']}")
        except Exception as exc:  # noqa: BLE001 - one person's alerts never stop the others
            log.warning("alert scan failed for a user: %s", type(exc).__name__)
    return queued
