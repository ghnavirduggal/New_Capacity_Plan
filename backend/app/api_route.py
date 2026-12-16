"""How every API route reads a JSON body (review RA7-5).

FastAPI reads and parses a JSON body before the route's dependencies run, on the event loop.
A 25 MB body of ``[{},{},...]`` becomes about 650 MB of Python objects and stalls every other
request while it parses. The sign-in check now runs first (security.AuthGateMiddleware); this
route class also bounds what a signed-in caller can make the parser do:

* the number of JSON objects and arrays is counted on the raw bytes first (``{`` and ``[``,
  an upper bound) and a body over ``JSON_NODE_BUDGET`` is refused with 413 before parsing;
* the parse itself runs in a worker thread, so the event loop keeps serving other requests;
* routes whose bodies are always small (``SMALL_BODY_PATHS``) accept at most 1 MB.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any

import anyio
from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

#: Objects + arrays in one body. A 25 MB roster upload has about 280,000 rows.
JSON_NODE_BUDGET = 500_000
SMALL_BODY_BYTES = 1024 * 1024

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


def _is_json(content_type: str | None) -> bool:
    if not content_type:
        return True          # FastAPI parses a body without a content type as JSON
    main = content_type.split(";", 1)[0].strip().lower()
    return main == "application/json" or (main.startswith("application/") and main.endswith("+json"))


def json_nodes(body: bytes) -> int:
    """Upper bound on the objects and arrays a JSON body parses into (brackets inside
    strings are counted too, which only makes the bound safer)."""
    return body.count(b"{") + body.count(b"[")


def parse_json(body: bytes) -> Any:
    return json.loads(body)


class GuardedRoute(APIRoute):
    def __init__(self, path: str, endpoint: Callable[..., Any], *, max_body_size: int | None = None, **kwargs: Any):
        if max_body_size is None and path in SMALL_BODY_PATHS:
            max_body_size = SMALL_BODY_BYTES
        super().__init__(path, endpoint, max_body_size=max_body_size, **kwargs)

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        if self.body_field is None:
            return handler

        async def guarded(request: Request) -> Response:
            if _is_json(request.headers.get("content-type")):
                body = await request.body()          # cached on the request; FastAPI reuses it
                if body:
                    if json_nodes(body) > JSON_NODE_BUDGET:
                        raise HTTPException(413, "Request body has too many items: split it into smaller requests.")
                    try:
                        # Starlette caches the parsed value here, so FastAPI does not parse again.
                        request._json = await anyio.to_thread.run_sync(parse_json, body)
                    except ValueError:
                        raise HTTPException(422, "The request body is not valid JSON.") from None
            return await handler(request)

        return guarded
