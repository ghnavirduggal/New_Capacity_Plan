"""RA12-2: a feed server that answers one byte at a time held the fetch (and, with "Run now",
an API request thread and a database connection) for ever. Every outbound call now has an
overall deadline, and no API route fetches from a third party."""

from __future__ import annotations

import ast
import socket
import threading
import time
from pathlib import Path

import pytest

from app import feeds, notify
from app.config import Settings

APP = Path(__file__).resolve().parents[1] / "app"


class Drip:
    """A local HTTP server that sends its answer one byte every ``step`` seconds, either the
    body (``headers_slow`` False) or the headers themselves."""

    def __init__(self, headers_slow: bool = False, step: float = 0.1):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.headers_slow, self.step, self.stop = headers_slow, step, threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.recv(65536)
            if self.headers_slow:
                conn.sendall(b"HTTP/1.1 200 OK\r\n")
                payload = b"X-Slow: " + b"a" * 10_000_000
            else:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10000000\r\n\r\n")
                payload = b"a" * 10_000_000
            for b in payload:
                if self.stop.is_set():
                    return
                conn.sendall(bytes([b]))
                time.sleep(self.step)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.sock.close()


def _settings(**kw) -> Settings:
    return Settings(env="development", feeds_allow_http=True, feeds_allow_private=True,
                    feeds_timeout=1.0, feeds_total_seconds=1.5, **kw)


@pytest.mark.parametrize("headers_slow", [False, True], ids=["slow body", "slow headers"])
def test_fetch_stops_at_the_overall_deadline(headers_slow):
    srv = Drip(headers_slow=headers_slow)
    try:
        t0 = time.monotonic()
        with pytest.raises(feeds.FetchError, match="too slow"):
            feeds.http_request(f"http://127.0.0.1:{srv.port}/f.csv", _settings())
        took = time.monotonic() - t0
        # Each byte arrives well inside the 1 s read timeout, so only the 1.5 s deadline ends it.
        assert 1.3 < took < 3.5, took
    finally:
        srv.close()


def test_a_call_can_ask_for_a_shorter_deadline():
    srv = Drip()
    try:
        t0 = time.monotonic()
        with pytest.raises(feeds.FetchError, match="too slow"):
            feeds.http_request(f"http://127.0.0.1:{srv.port}/f.csv", _settings(), total_seconds=0.5)
        assert time.monotonic() - t0 < 2.0
    finally:
        srv.close()


def test_a_redirecting_teams_webhook_is_not_counted_as_delivered():
    """A 3xx answer means nothing reached Teams, so the message must stay retryable."""
    srv = socket.create_server(("127.0.0.1", 0))

    def answer():
        conn, _ = srv.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/x\r\nContent-Length: 0\r\n\r\n")

    threading.Thread(target=answer, daemon=True).start()
    try:
        with pytest.raises(notify.DeliveryError, match="HTTP 302"):
            notify.send_teams(_settings(teams_allowed_hosts=["127.0.0.1"]), f"http://127.0.0.1:{srv.getsockname()[1]}/hook", "s", "b", "")
    finally:
        srv.close()


def _calls(tree: ast.AST, names: set[str]) -> list[int]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in names:
                out.append(node.lineno)
    return out


def test_no_api_route_fetches_from_a_third_party():
    """Guard: a request thread never waits on another server (feeds run in the worker)."""
    bad = {}
    for path in sorted((APP / "routers").glob("*.py")):
        hits = _calls(ast.parse(path.read_text()), {"http_request", "run_feed", "run_due_feeds", "run_claimed",
                                                    "urlopen", "send_teams"})
        if hits:
            bad[path.name] = hits
    assert not bad, bad


def test_every_outbound_http_call_goes_through_http_request():
    """Guard: the deadline and address checks live in feeds.http_request; nothing else opens
    an HTTP connection to another server."""
    bad = {}
    for path in sorted(APP.rglob("*.py")):
        if path.name == "feeds.py" or "__pycache__" in path.parts:
            continue
        src = path.read_text()
        if any(s in src for s in ("urlopen(", "HTTPConnection(", "HTTPSConnection(", "import requests", "import httpx")):
            bad[str(path.relative_to(APP))] = True
    assert not bad, bad


@pytest.mark.parametrize("headers_slow", [False, True], ids=["slow body", "slow headers"])
def test_fetch_through_a_proxy_stops_at_the_overall_deadline(monkeypatch, headers_slow):
    """Review on #133: the egress-proxy path had no watchdog."""
    srv = Drip(headers_slow=headers_slow)
    target = Drip()          # never reached: the "proxy" answers itself
    try:
        for k in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(k, f"http://127.0.0.1:{srv.port}")
        for k in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(k, "")
        t0 = time.monotonic()
        with pytest.raises(feeds.FetchError, match="too slow"):
            feeds.http_request(f"http://127.0.0.1:{target.port}/f.csv", _settings())
        assert time.monotonic() - t0 < 3.5
    finally:
        srv.close()
        target.close()


def test_pinned_fetch_cut_when_the_deadline_fires_while_connecting(monkeypatch):
    """Review on #133: the pinned path's watchdog did nothing if it fired before the socket
    existed, so a server then dripping headers held the fetch. The connection is tracked like the
    proxy path's: it refuses to connect after the deadline and is cut if it fires mid-connect."""
    t = feeds._Tracked()
    conn = t._track(__import__("http.client").client.HTTPConnection("127.0.0.1", 9, timeout=1))
    t.abort()                                    # the deadline fires before connect() runs
    with pytest.raises(feeds.FetchError):
        conn.connect()
    src = Path(feeds.__file__).read_text()
    body = src[src.index("def _pinned("):src.index("def auth_headers(")]
    assert "_Tracked()" in body and "tracked.abort" in body
