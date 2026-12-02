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
from typing import Any

from fastapi import Depends, HTTPException, Request
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .security import ROLE_VIEWER, Principal, require_role

log = logging.getLogger("capacity.db")


def create_pool(dsn: str, max_size: int) -> ConnectionPool:
    pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row, "autocommit": False},
        open=False,
        name="capacity",
    )
    pool.open(wait=False)
    return pool


class Db:
    """Thin wrapper over a connection inside the request transaction."""

    def __init__(self, conn: Connection, principal: Principal, user_id: str, tenant_id: str):
        self.conn = conn
        self.principal = principal
        self.user_id = user_id
        self.tenant_id = tenant_id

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
        yield Db(conn, principal, row["user_id"], row["tenant_id"])


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value)
