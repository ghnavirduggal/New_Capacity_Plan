"""PostgreSQL access.

Every API request that touches data gets ONE transaction on a pooled
connection, opened by :func:`get_db`. The first statement is
``app.begin_request(...)`` with the identity from the *already verified*
token; it sets transaction-local context that every Row-Level Security policy
depends on. The transaction commits if the endpoint succeeds and rolls back on
any error, and the context disappears with it, so pooled connections never
carry one user's context into another request.

Long calculations do not pin that connection (review RC5-2): while the request
has only read, :func:`release_request_connections` (called by the calculation
cache before it computes) commits and returns the connection to the pool, and
the next query takes a pooled connection again and repeats ``begin_request``.
Reads run at READ COMMITTED, so each statement already sees its own snapshot and
nothing is lost. A transaction that has written, locked rows or called a
function that may write is never released early, so writes stay atomic.

Only parameterised queries are used anywhere (psycopg placeholders); no SQL is
ever built from user input.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from fastapi import Depends, HTTPException, Request
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .security import ROLE_VIEWER, Principal, require_role

log = logging.getLogger("capacity.db")


def create_pool(dsn: str, max_size: int, notify_max_idle_days: int = 30, query_seconds: int = 30) -> ConnectionPool:
    days = str(min(max(int(notify_max_idle_days), 1), 3650))

    def configure(conn: Connection) -> None:
        # Session setting read by app.notify_idle_days() (migration 011): who may
        # still receive notifications. Set by the deployment, never by a request.
        conn.execute("SELECT set_config('app.notify_max_idle_days', %s, false)", (days,))
        # One statement may run this long, waiting for a lock included (spec 0014; 0 = no limit).
        conn.execute("SELECT set_config('statement_timeout', %s, false)", (f"{int(query_seconds)}s",))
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


# Dbs of the current request that may give their connection back during a calculation.
# The middleware puts a fresh list in this variable per request; worker threads copy the
# context, so they share that same list object.
_request_dbs: ContextVar[list | None] = ContextVar("capacity_request_dbs", default=None)

# Functions that only read; any other ``app.<fn>(`` call may write.
_READ_ONLY_FN = re.compile(r"app\.(can_|is_|current_|notify_idle_days)", re.I)
_FN_CALL = re.compile(r"app\.[a-z_]+\s*\(", re.I)
_WRITE_WORDS = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|FOR\s+(NO\s+KEY\s+)?UPDATE|FOR\s+(KEY\s+)?SHARE|PG_ADVISORY\w*|NEXTVAL|SETVAL)\b", re.I)


def _read_only(sql: str) -> bool:
    head = sql.lstrip()[:6].upper()
    if not (head == "SELECT" or head.startswith("WITH")):
        return False
    if _WRITE_WORDS.search(sql):
        return False
    return all(_READ_ONLY_FN.match(m.group()) for m in _FN_CALL.finditer(sql))


class Db:
    """Thin wrapper over a connection inside the request transaction."""

    def __init__(self, conn: Connection, principal: Principal, user_id: str, tenant_id: str, source: str = "upload",
                 pool: ConnectionPool | None = None, cm: Any = None):
        self._conn: Connection | None = conn
        self._pool = pool                 # set when the connection may be given back (see release)
        self._cm = cm                     # the pool's context manager that owns _conn
        self._dirty = False               # wrote, locked or called a function that may write
        self._memory: dict[Any, Any] = {}
        self.principal = principal
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.source = source            # how data arrives: upload (a person), push (API key) or pull (feed)
        self.dq_last: dict | None = None  # result of the last data-quality check in this transaction
        self.saved_part = False           # commit_and_release kept something: an error no longer undoes it all
        self.settings: Any = None         # app Settings (links in notifications), when known

    @classmethod
    def open(cls, pool: ConnectionPool, principal: Principal, source: str = "upload") -> Db:
        cm, conn, user_id, tenant_id = _checkout(pool, principal)
        return cls(conn, principal, user_id, tenant_id, source, pool=pool, cm=cm)

    @property
    def conn(self) -> Connection:
        """Direct access (savepoints, cursors): treated as a write, so never released early."""
        self._dirty = True
        return self._c()

    def _c(self) -> Connection:
        if self._conn is None:
            self._cm, self._conn, self.user_id, self.tenant_id = _checkout(self._pool, self.principal)
        return self._conn

    def _exec(self, sql: str, params: tuple | dict):
        if not self._dirty and not _read_only(sql):
            self._dirty = True
        return self._c().execute(sql, params)

    def all(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        cur = self._exec(sql, params)
        return cur.fetchall() if cur.description else []

    def one(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        cur = self._exec(sql, params)
        return cur.fetchone() if cur.description else None

    def run(self, sql: str, params: tuple | dict = ()) -> int:
        self._dirty = True
        return self._c().execute(sql, params).rowcount

    def activity(self, action: str, entity_type: str = "", plan_id: int | None = None, payload: dict | None = None) -> None:
        self.run(
            "INSERT INTO app.activity (actor_id, action, entity_type, plan_id, payload)"
            " VALUES (app.current_user_id(), %s, %s, %s, %s)",
            (action[:500], entity_type[:60], plan_id, Jsonb(payload or {})),
        )

    def memory(self) -> dict[Any, Any] | None:
        """Data already read by this request, for pages that read the same Settings and uploads
        for every plan. None once the request has written or locked anything: from then on every
        read goes to the database, so a save never sees figures from before it. Whoever stores
        something here hands out copies."""
        if self._dirty:
            self._memory.clear()
            return None
        return self._memory

    def release(self) -> bool:
        """Commit a read-only transaction and give the connection back to the pool; the
        next query takes one again. Returns False (and keeps it) once anything was written."""
        if self._pool is None or self._cm is None or self._dirty:
            return False
        cm, self._cm, self._conn = self._cm, None, None
        cm.__exit__(None, None, None)
        return True

    def commit_and_release(self) -> None:
        """Commit what was written so far and give the connection back; the next query opens a
        new transaction. For batches of independent units, so one unit's row locks are not held
        while the next is calculated (RA10-6: a Workspace refresh of 20 plans)."""
        self._memory.clear()
        if self._pool is None or self._cm is None:
            return
        self.saved_part = self.saved_part or self._dirty
        cm, self._cm, self._conn = self._cm, None, None
        cm.__exit__(None, None, None)
        self._dirty = False

    def close(self, exc: BaseException | None = None, keep: bool = False) -> None:
        """End the transaction: commit, or roll back on ``exc`` unless ``keep``."""
        cm, self._cm, self._conn = self._cm, None, None
        if cm is None:
            return
        if exc is None or keep:
            cm.__exit__(None, None, None)
        else:
            cm.__exit__(type(exc), exc, exc.__traceback__)


@contextmanager
def request_scope() -> Iterator[None]:
    """Per-request list of Dbs that may be released during calculations (middleware)."""
    token = _request_dbs.set([])
    try:
        yield
    finally:
        _request_dbs.reset(token)


def _register(db: Db) -> None:
    dbs = _request_dbs.get()
    if dbs is not None:
        dbs.append(db)


def _unregister(db: Db) -> None:
    dbs = _request_dbs.get()
    if dbs is not None and db in dbs:
        dbs.remove(db)


def request_caller() -> str | None:
    """Who the current request runs for (tenant|issuer|subject), or None outside a request
    (worker, scripts). Used to bound one caller's concurrent calculations (review RA6-3)."""
    for db in _request_dbs.get() or []:
        p = getattr(db, "principal", None)
        if p is not None:
            return f"{getattr(p, 'tenant_key', '')}|{getattr(p, 'issuer', '')}|{getattr(p, 'subject', '')}"
    return None


def release_request_connections() -> int:
    """Give back the pooled connections the current request holds only for reading."""
    dbs = _request_dbs.get() or []
    return sum(1 for db in list(dbs) if db.release())


def get_db(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_VIEWER)),
) -> Iterator[Db]:
    pool: ConnectionPool | None = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "Database is not configured")
    with session(pool, principal) as db:
        db.settings = request.app.state.settings
        request.state.db = db             # for the time-limit answer (spec 0014)
        yield db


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


def _begin_request(conn: Connection, principal: Principal) -> tuple[str, str]:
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
    return row["user_id"], row["tenant_id"]


def _checkout(pool: ConnectionPool, principal: Principal) -> tuple[Any, Connection, str, str]:
    """Take a pooled connection and begin the request on it (given back if that fails):
    (the pool's context manager, connection, user id, tenant id)."""
    cm = pool.connection()
    conn = cm.__enter__()
    try:
        return (cm, conn, *_begin_request(conn, principal))
    except BaseException as exc:
        cm.__exit__(type(exc), exc, exc.__traceback__)
        raise


def begin(conn: Connection, principal: Principal, source: str = "upload") -> Db:
    """Start the request context for ``principal`` on ``conn`` (first statement of a transaction).
    The caller owns the connection, so this Db never gives it back early."""
    user_id, tenant_id = _begin_request(conn, principal)
    return Db(conn, principal, user_id, tenant_id, source)


@contextmanager
def session(pool: ConnectionPool, principal: Principal, source: str = "upload") -> Iterator[Db]:
    """One transaction as ``principal`` outside a request (feeds, push, worker jobs).
    Same commit/rollback rules as get_db, including keeping data-quality rejections."""
    db = Db.open(pool, principal, source)
    _register(db)
    try:
        yield db
    except BaseException as exc:
        # A load rejected by data-quality checks: nothing was written except the
        # dq_results row recording the rejection, which must survive.
        db.close(exc, keep=_keeps_record(exc))
        raise
    else:
        db.close()
    finally:
        _unregister(db)


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value)
