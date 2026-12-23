"""Move every stored secret to the current encryption key (review RA5-6).

Feed credentials, feed URL query strings and Teams webhook URLs are encrypted with
CAPACITY_SECRETS_KEY. To rotate the key:

1. set the new key as CAPACITY_SECRETS_KEY and the previous one as
   CAPACITY_SECRETS_KEY_OLD on the API and the worker, and restart them;
2. run this script once with the same two variables and a database DSN that can
   read every tenant's rows (a superuser / admin DSN, with dbname set to the application database):

       CAPACITY_SECRETS_KEY=... CAPACITY_SECRETS_KEY_OLD=... \\
         python -m scripts.rotate_secrets --admin-dsn "host=... user=postgres dbname=capacity"

   Add --dry-run to only count. It re-encrypts each value under the new key with
   the same purpose and tenant binding, and reports what is left;
3. when it reports "0 still on an old key", remove CAPACITY_SECRETS_KEY_OLD and
   restart.

Values that cannot be decrypted with either key are listed (by table and row id,
never their content) and left unchanged: their owners must enter them again.
Re-saving a feed or your notification settings in the app also re-encrypts.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter

import psycopg
from psycopg.rows import dict_row

from app.crypto import SecretsUnavailable, Vault, key_id
from app.feeds import CRED_PURPOSE, URL_QUERY_PURPOSE
from app.notify import TEAMS_PURPOSE

# (table, key column, encrypted column, purpose)
COLUMNS = (
    ("data_feeds", "id", "credentials_enc", CRED_PURPOSE),
    ("data_feeds", "id", "url_query_enc", URL_QUERY_PURPOSE),
    ("notification_prefs", "user_id", "teams_webhook_enc", TEAMS_PURPOSE),
)
# Fixed statements only: identifiers come from COLUMNS above, never from input.
_SELECT = {c: f"SELECT {k}::text AS k, tenant_id::text AS t, {c} AS v FROM app.{t} WHERE {c} IS NOT NULL"  # nosec B608
           for t, k, c, _ in COLUMNS}
_UPDATE = {c: f"UPDATE app.{t} SET {c} = %s WHERE {k}::text = %s AND {c} = %s" for t, k, c, _ in COLUMNS}  # nosec B608


def rotate(conn: psycopg.Connection, vault: Vault, dry_run: bool = False) -> dict:
    """Re-encrypt every stored secret under the current key. Returns counts per column
    plus the rows that could not be decrypted."""
    if not vault.available:
        raise SecretsUnavailable("CAPACITY_SECRETS_KEY is not set")
    report: dict = {"moved": Counter(), "current": Counter(), "unreadable": []}
    for table, _key, col, purpose in COLUMNS:
        for row in conn.execute(_SELECT[col]).fetchall():
            if vault.is_current(row["v"]):
                report["current"][col] += 1
                continue
            try:
                new = vault.reencrypt(row["v"], purpose, row["t"])
            except SecretsUnavailable as exc:
                report["unreadable"].append({"table": table, "column": col, "row": row["k"], "key": key_id(row["v"]),
                                             "reason": str(exc)})
                continue
            if not dry_run:
                # Only if unchanged since it was read (someone may have saved meanwhile).
                conn.execute(_UPDATE[col], (new, row["k"], row["v"]))
            report["moved"][col] += 1
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--admin-dsn", required=True, help="DSN that can read all tenants' rows (bypasses row-level security)")
    ap.add_argument("--dry-run", action="store_true", help="count only, change nothing")
    args = ap.parse_args(argv)
    vault = Vault(os.environ.get("CAPACITY_SECRETS_KEY"), os.environ.get("CAPACITY_SECRETS_KEY_OLD"))
    with psycopg.connect(args.admin_dsn, row_factory=dict_row) as conn:
        report = rotate(conn, vault, args.dry_run)
        if args.dry_run:
            conn.rollback()
    verb = "would move" if args.dry_run else "moved"
    for _t, _k, col, _p in COLUMNS:
        print(f"{col}: {verb} {report['moved'][col]}, already on the current key {report['current'][col]}")
    for u in report["unreadable"]:
        print(f"UNREADABLE {u['table']}.{u['column']} row {u['row']} (key {u['key'] or '?'}): {u['reason']}")
    left = len(report["unreadable"]) + (sum(report["moved"].values()) if args.dry_run else 0)
    print(f"{left} still on an old key" + ("; CAPACITY_SECRETS_KEY_OLD can be removed" if left == 0 else ""))
    return 1 if report["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
