"""RC11-13d: a SIGTERM while the worker sleeps between passes ends it without another pass."""

from __future__ import annotations

import signal
import sys
import time
from types import SimpleNamespace

from app import worker


def test_sigterm_during_sleep_runs_no_more_passes(monkeypatch):
    passes = []
    monkeypatch.setattr(sys, "argv", ["worker"])
    monkeypatch.setattr(worker, "settings_from_env", lambda: type("S", (), {"database_url": "", "db_pool_max": 1,
                                                                             "notify_max_idle_days": 1, "db_query_seconds": 30, "worker_poll_seconds": 5})())
    monkeypatch.setattr(worker, "create_pool", lambda *a: type("P", (), {"wait": lambda self: None, "close": lambda self: None})())
    monkeypatch.setattr(worker, "run_once", lambda pool, settings, runner=None: passes.append(1) or {})
    monkeypatch.setattr(worker, "FeedRunner", lambda pool, settings: type("R", (), {"close": lambda self: None, "join": lambda self: None})())
    old = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(worker.time, "sleep", lambda s: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))
    try:
        worker.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    assert passes == [1]


def test_the_pool_stays_open_until_a_running_pull_ends(monkeypatch):
    """The pool was closed while a pull still ran, so it could not record its end or free its claim."""
    from app import feeds

    events = []
    pool = SimpleNamespace(wait=lambda: None, close=lambda: events.append("pool closed"))
    monkeypatch.setattr(sys, "argv", ["worker"])
    monkeypatch.setattr(worker, "settings_from_env", lambda: SimpleNamespace(database_url="", db_pool_max=1, notify_max_idle_days=1, db_query_seconds=30,
                                                                             worker_poll_seconds=5, feeds_workers=1))
    monkeypatch.setattr(worker, "create_pool", lambda *a: pool)
    monkeypatch.setattr(worker.FeedRunner.close, "__defaults__", (0.05,))     # do not wait the full 5 s
    monkeypatch.setattr(feeds, "claim_feeds", lambda _pool, _n: [{"feed_id": 1}])
    monkeypatch.setattr(feeds, "run_claimed", lambda *_a: (time.sleep(0.6), events.append("pull ended")))
    old = signal.getsignal(signal.SIGTERM)

    def one_pass(_pool, _settings, runner=None):
        runner.start_due()
        time.sleep(0.1)
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        return {}

    monkeypatch.setattr(worker, "run_once", one_pass)
    try:
        worker.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    assert events == ["pull ended", "pool closed"]


def test_a_failed_clean_up_does_not_stop_the_worker(caplog):
    def connection():
        raise RuntimeError("database down")

    worker.clean_up(SimpleNamespace(connection=connection))
    assert "clean-up failed: RuntimeError" in caplog.text
