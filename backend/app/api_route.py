"""How every API route reads a JSON body (reviews RA7-5, RA8-2, RA8-3, RA8-7).

FastAPI reads and parses a JSON body before the route's dependencies run. A 25 MB body of
short values becomes 300-600 MB of Python objects; a few at once used to exceed the API's
memory limit and take it down for every tenant. The sign-in gate and the caller's own rate
limit run first (security.AuthGateMiddleware); then every JSON body, including the API-key
push route and JSON files (``read_json``), meets the same bounds:

* bytes per route: ``DEFAULT_BODY_BYTES`` (2 MB) unless the route is a data upload listed in
  ``LARGE_BODY_PATHS`` (the app-wide MAX_BODY_BYTES, 25 MB); a few routes take only 1 MB;
* values: objects, arrays and every value in them are counted on the raw bytes first
  (``{``, ``[``, ``,`` and ``:``; an upper bound) and a body over ``JSON_VALUE_BUDGET`` is
  refused with 413 before parsing;
* memory: a body over 1 MB holds one of ``LARGE_BODY_SLOTS`` process-wide slots while it is
  parsed and handled (503 + Retry-After when all are taken), and one caller holds at most one;
* depth: a body nested too deeply for the parser is a 422, not a 500;
* the parse runs in a worker thread, so the event loop keeps serving other requests.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Coroutine
from typing import Any

import anyio
from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

#: Objects + arrays + values in one body. 200,000 rows (MAX_ROWS) of ~10 fields is ~4.2 million;
#: worst case about 70 bytes of Python objects each, so one body stays near 350 MB.
JSON_VALUE_BUDGET = 5_000_000
#: Objects + arrays alone (one per row): bounds the costliest shape, ``[{},{},...]``.
JSON_NODE_BUDGET = 500_000
# Real request bodies nest a handful of levels (a table: list > row > value). RA9-3.
JSON_MAX_DEPTH = 64
SMALL_BODY_BYTES = 1024 * 1024
DEFAULT_BODY_BYTES = 2 * 1024 * 1024
#: Bodies over this size count against the large-body slots.
LARGE_BODY_THRESHOLD = 1024 * 1024
#: Large bodies being parsed or handled at once in this process (each up to ~600 MB worst case
#: at 25 MB; three fit the 2 GB api container). Beyond it: 503, try again shortly.
LARGE_BODY_SLOTS = 3

#: Routes that only ever receive a few fields (ids, flags, one setting group).
SMALL_BODY_PATHS = frozenset({
    "/api/user", "/api/users/display", "/api/admin/users/deactivate", "/api/admin/users/reactivate",
    "/api/settings/viewer-columns", "/api/forecast/settings/delete", "/api/planning/plan/delete",
    "/api/planning/plan/save-as", "/api/planning/plan/extend", "/api/planning/plan/scenarios/delete",
    "/api/planning/plan/scenarios/apply", "/api/alerts", "/api/alerts/snooze", "/api/alerts/unsnooze",
    "/api/cost/settings/delete", "/api/planning/plan/baselines/delete", "/api/deflection/initiatives/delete",
    "/api/integrations/keys", "/api/integrations/keys/revoke", "/api/integrations/feeds/delete",
    "/api/integrations/feeds/run", "/api/notifications/prefs",
})

#: Data uploads: the only routes that accept the app-wide MAX_BODY_BYTES (25 MB). Every other
#: route takes at most DEFAULT_BODY_BYTES, so a new route is small unless someone adds it here.
LARGE_BODY_PATHS = frozenset({
    "/api/uploads/timeseries", "/api/uploads/timeseries/preview", "/api/demand", "/api/demand/preview",
    "/api/dq/check", "/api/forecast/attrition", "/api/forecast/attrition/raw", "/api/forecast/budget",
    "/api/forecast/dataset", "/api/forecast/headcount", "/api/forecast/holidays", "/api/forecast/ingest/original",
    "/api/forecast/new-hire", "/api/forecast/new-hire/ingest", "/api/forecast/roster", "/api/forecast/roster/normalize",
    "/api/forecast/shrinkage", "/api/forecast/shrinkage/raw", "/api/hiring/actuals", "/api/planning/plan/table",
    "/api/planning/plan/table/append", "/api/planning/plan/new-hire/classes", "/api/staffing/plan",
    "/api/staffing/upload",
    # API-key pushes from ETL tools carry the same files as the upload page (RA9-2: they were
    # left in the 2 MB tier by #93 and got a plain-text 413 above it).
    "/api/feeds/push/{kind}",
})


def _is_json(content_type: str | None) -> bool:
    if not content_type:
        return True          # FastAPI parses a body without a content type as JSON
    main = content_type.split(";", 1)[0].strip().lower()
    return main == "application/json" or (main.startswith("application/") and main.endswith("+json"))


def json_nodes(body: bytes) -> int:
    """Upper bound on the objects and arrays a JSON body parses into (brackets inside
    strings are counted too, which only makes the bound safer)."""
    return body.count(b"{") + body.count(b"[")


def json_values(body: bytes) -> int:
    """Upper bound on every value a JSON body parses into: containers, plus one per separator
    (RA8-2: counting only containers let 25 MB of short strings through, ~300 MB parsed)."""
    return json_nodes(body) + body.count(b",") + body.count(b":") + 1


def check_json_budget(body: bytes) -> None:
    """413 before parsing when the body would parse into too many values."""
    if json_nodes(body) > JSON_NODE_BUDGET or json_values(body) > JSON_VALUE_BUDGET:
        raise HTTPException(413, "Request body has too many items: split it into smaller requests.")


def parse_json(body: bytes) -> Any:
    """The one place request data is turned from JSON text into Python (guard test)."""
    return json.loads(body)


def decode_json(body: bytes) -> Any:
    """Budget-checked parse for any JSON from outside (request bodies, pushed or fetched files).
    Raises HTTPException 413 (too many values) or 422 (not JSON, or nested too deeply)."""
    check_json_budget(body)
    try:
        value = parse_json(body)
    except (ValueError, RecursionError):
        # RecursionError: the parser's own depth limit (RA8-7: 200 KB of '[' gave a 500).
        raise HTTPException(422, "The request body is not valid JSON or is nested too deeply.") from None
    if too_deep(value):
        # RA9-3: 1,000-10,000 levels parse, then fail in a route's own recursive code (a 500),
        # and ~280 levels saved into a table made every later load of it fail.
        raise HTTPException(422, f"The request body is nested too deeply (more than {JSON_MAX_DEPTH} levels).")
    return value


def too_deep(value: Any, limit: int | None = None) -> bool:
    """True when containers nest more than ``limit`` levels (iterative: no recursion of its own;
    linear in the values, which JSON_NODE_BUDGET already bounds)."""
    limit = JSON_MAX_DEPTH if limit is None else limit
    stack = [(value, 0)]
    while stack:
        v, d = stack.pop()
        if isinstance(v, dict):
            v = v.values()
        elif not isinstance(v, list):
            continue
        if d >= limit:
            return True
        stack.extend((c, d + 1) for c in v if isinstance(c, (dict, list)))
    return False


class _Slots:
    """Large bodies alive at once, process-wide, and one per caller (RA8-2)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: set[str] = set()
        self._count = 0

    def take(self, who: str) -> None:
        with self._lock:
            if who in self._busy:
                raise HTTPException(429, "You already have a large upload in progress: wait for it to finish.",
                                    headers={"Retry-After": "5"})
            if self._count >= LARGE_BODY_SLOTS:
                raise HTTPException(503, "The server is busy with other large uploads: try again in a few seconds.",
                                    headers={"Retry-After": "5"})
            self._busy.add(who)
            self._count += 1

    def give(self, who: str) -> None:
        with self._lock:
            if who in self._busy:
                self._busy.discard(who)
                self._count -= 1


large_bodies = _Slots()


def caller_key(request: Request) -> str:
    principal = getattr(request.state, "verified_principal", None) or getattr(request.state, "principal", None)
    if principal is not None:
        return f"user:{getattr(principal, 'tenant_key', '')}|{getattr(principal, 'issuer', '')}|{principal.subject}"
    return f"addr:{request.client.host if request.client else 'unknown'}"


@contextlib.contextmanager
def hold_large_body(body: bytes, who: str):
    """Hold a large-body slot for a body over 1 MB while the caller parses AND handles it, so
    the process-wide bound covers the parsed rows too (review on #93)."""
    if len(body) <= LARGE_BODY_THRESHOLD:
        yield
        return
    large_bodies.take(who)
    try:
        yield
    finally:
        large_bodies.give(who)


async def read_json(body: bytes) -> Any:
    """Parse a JSON body from outside under every bound: values and depth. The caller holds
    hold_large_body() around the parse and the handling of the result."""
    return await anyio.to_thread.run_sync(decode_json, body)


class GuardedRoute(APIRoute):
    def __init__(self, path: str, endpoint: Callable[..., Any], *, max_body_size: int | None = None, **kwargs: Any):
        if max_body_size is None:
            if path in SMALL_BODY_PATHS:
                max_body_size = SMALL_BODY_BYTES
            elif path not in LARGE_BODY_PATHS:
                max_body_size = DEFAULT_BODY_BYTES
        super().__init__(path, endpoint, max_body_size=max_body_size, **kwargs)

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        if self.body_field is None:
            return handler

        async def guarded(request: Request) -> Response:
            if not _is_json(request.headers.get("content-type")):
                return await handler(request)
            body = await request.body()          # cached on the request; FastAPI reuses it
            if not body:
                return await handler(request)
            who = caller_key(request)
            if len(body) <= LARGE_BODY_THRESHOLD:
                # Starlette caches the parsed value here, so FastAPI does not parse again.
                request._json = await anyio.to_thread.run_sync(decode_json, body)
                return await handler(request)
            # A large body keeps its slot until the handler is done with the parsed rows.
            large_bodies.take(who)
            try:
                request._json = await anyio.to_thread.run_sync(decode_json, body)
                return await handler(request)
            finally:
                large_bodies.give(who)

        return guarded
