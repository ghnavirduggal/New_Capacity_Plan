"""Create (or upgrade) a CAP-CONNECT database and register a tenant.

Run by a DBA with an administrative DSN — never by the API:

    python -m scripts.init_db --admin-dsn "host=... user=postgres" --db capacity \
        --tenant-key default --tenant-name "My Organisation"

Set the app role password afterwards from your secrets manager, e.g.
    ALTER ROLE capacity_app PASSWORD '<from vault>';
or (preferred) configure IAM / Entra database authentication.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg
from psycopg import sql

_here = Path(__file__).resolve()
MIGRATIONS = next((p for p in (_here.parents[2] / "db" / "migrations", Path("/db/migrations")) if p.is_dir()), Path("/db/migrations"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-dsn", required=True)
    ap.add_argument("--db", default="capacity")
    ap.add_argument("--tenant-key", default="default")
    ap.add_argument("--tenant-name", default="Default organisation")
    ap.add_argument("--app-password", help="Local development only; use a secrets manager elsewhere")
    args = ap.parse_args()

    with psycopg.connect(args.admin_dsn, autocommit=True) as c:
        c.execute((MIGRATIONS / "000_bootstrap.sql").read_text())
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (args.db,)).fetchone():
            c.execute(sql.SQL("CREATE DATABASE {} OWNER capacity_owner ENCODING 'UTF8' TEMPLATE template0").format(sql.Identifier(args.db)))
            c.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(args.db)))
            c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO capacity_app").format(sql.Identifier(args.db)))
        if args.app_password:
            c.execute(sql.SQL("ALTER ROLE capacity_app PASSWORD {}").format(sql.Literal(args.app_password)))

    info = psycopg.conninfo.conninfo_to_dict(args.admin_dsn)
    info["dbname"] = args.db
    with psycopg.connect(psycopg.conninfo.make_conninfo(**info), autocommit=True) as c:
        exists = c.execute("SELECT to_regclass('app.plans') IS NOT NULL").fetchone()[0]
        if not exists:
            c.execute("SET ROLE capacity_owner")
            c.execute((MIGRATIONS / "001_init.sql").read_text())
            c.execute("RESET ROLE")
            print("schema created")
        c.execute(
            "INSERT INTO app.tenants (tenant_key, name) VALUES (%s, %s) ON CONFLICT (tenant_key) DO NOTHING",
            (args.tenant_key, args.tenant_name),
        )
        print(f"tenant '{args.tenant_key}' ready")


if __name__ == "__main__":
    main()
