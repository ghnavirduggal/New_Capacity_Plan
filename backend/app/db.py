"""PostgreSQL access.

Every API request that touches data gets ONE transaction on a pooled
connection, opened by :func:`get_db`. The first statement is
``app.begin_request(...)`` with the identity from the *already verified*
token; it sets transaction-local context that every Row-Level Security policy
depends on. The transaction commits if the endpoint succeeds and rolls back on
any error, and the context disappears with it, so pooled connections never
carry one user's context into another request.

Only parameterised queries are used anywhere (psycopg placeholders); no SQL is
ever built from user input.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import Depends, HTTPException, Request
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .security import ROLE_VIEWER, Principal, require_role

log = logging.getLogger("capacity.db")


def create_pool(dsn: str, max_size: int, notify_max_idle_days: int = 30) -> ConnectionPool:
    days = str(min(max(int(notify_max_idle_days), 1), 3650))

    def configure(conn: Connection) -> None:
        # Session setting read by app.notify_idle_days() (migration 011): who may
        # still receive notifications. Set by the deployment, never by a request.
        conn.execute("SELECT set_config('app.notify_max_idle_days', %s, false)", (days,))
        conn.commit()

    pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row, "autocommit": False},
        configure=configure,
        open=False,
        name="capacity",
    )
    pool.open(wait=False)
    return pool


class Db:
    """Thin wrapper over a connection inside the request transaction."""

    def __init__(self, conn: Connection, principal: Principal, user_id: str, tenant_id: str, source: str = "upload"):
        self.conn = conn
        self.principal = principal
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.source = source            # how data arrives: upload (a person), push (API key) or pull (feed)
        self.dq_last: dict | None = None  # result of the last data-quality check in this transaction
        self.settings: Any = None         # app Settings (links in notifications), when known

    def all(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        cur = self.conn.execute(sql, params)
        return cur.fetchall() if cur.description else []

    def one(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        cur = self.conn.execute(sql, params)
        return cur.fetchone() if cur.description else None

    def run(self, sql: str, params: tuple | dict = ()) -> int:
        return self.conn.execute(sql, params).rowcount

    def activity(self, action: str, entity_type: str = "", plan_id: int | None = None, payload: dict | None = None) -> None:
        self.run(
            "INSERT INTO app.activity (actor_id, action, entity_type, plan_id, payload)"
            " VALUES (app.current_user_id(), %s, %s, %s, %s)",
            (action[:500], entity_type[:60], plan_id, Jsonb(payload or {})),
        )


def get_db(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_VIEWER)),
) -> Iterator[Db]:
    pool: ConnectionPool | None = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "Database is not configured")
    with pool.connection() as conn:  # commits on success, rolls back on exception
        db = begin(conn, principal)
        db.settings = request.app.state.settings
        try:
            yield db
        except Exception as exc:
            if _keeps_record(exc):
                # A load rejected by data-quality checks: nothing was written except the
                # dq_results row recording the rejection, which must survive.
                conn.commit()
            raise


def active_viewer(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_VIEWER)),
) -> Principal:
    """Same identity checks as get_db (tenant, active account, membership sync) in a
    short transaction whose connection is returned to the pool at once: for endpoints
    that do slow work without the database (parsing an uploaded file)."""
    pool: ConnectionPool | None = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "Database is not configured")
    with pool.connection() as conn:
        begin(conn, principal)
    return principal


def active_viewer_if_db(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_VIEWER)),
) -> Principal:
    """active_viewer for routes that otherwise need no database (/api/me, the staffing
    calculator): a deactivated or removed account is refused whenever the app has a
    database. An app started without one (stateless tests) keeps the token-only check."""
    if request.app.state.pool is None:
        return principal
    return active_viewer(request, principal)


def _keeps_record(exc: Exception) -> bool:
    from .dq import DQBlocked

    return isinstance(exc, DQBlocked)


def begin(conn: Connection, principal: Principal, source: str = "upload") -> Db:
    """Start the request context for ``principal`` on ``conn`` (first statement of a transaction)."""
    row = conn.execute(
        "SELECT user_id::text, tenant_id::text FROM app.begin_request(%s, %s, %s, %s, %s, %s)",
        (
            principal.issuer,
            principal.subject,
            principal.tenant_key,
            principal.name,
            principal.email,
            sorted(principal.roles),
        ),
    ).fetchone()
    return Db(conn, principal, row["user_id"], row["tenant_id"], source)


@contextmanager
def session(pool: ConnectionPool, principal: Principal, source: str = "upload") -> Iterator[Db]:
    """One transaction as ``principal`` outside a request (feeds, push, worker jobs).
    Same commit/rollback rules as get_db, including keeping data-quality rejections."""
    with pool.connection() as conn:
        db = begin(conn, principal, source)
        try:
            yield db
        except Exception as exc:
            if _keeps_record(exc):
                conn.commit()
            raise


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value)
