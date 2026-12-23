"""RC11-13d: a SIGTERM while the worker sleeps between passes ends it without another pass."""

from __future__ import annotations

import signal
import sys

from app import worker


def test_sigterm_during_sleep_runs_no_more_passes(monkeypatch):
    passes = []
    monkeypatch.setattr(sys, "argv", ["worker"])
    monkeypatch.setattr(worker, "settings_from_env", lambda: type("S", (), {"database_url": "", "db_pool_max": 1,
                                                                             "notify_max_idle_days": 1, "worker_poll_seconds": 5})())
    monkeypatch.setattr(worker, "create_pool", lambda *a: type("P", (), {"wait": lambda self: None, "close": lambda self: None})())
    monkeypatch.setattr(worker, "run_once", lambda pool, settings, runner=None: passes.append(1) or {})
    monkeypatch.setattr(worker, "FeedRunner", lambda pool, settings: type("R", (), {"close": lambda self: None})())
    old = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(worker.time, "sleep", lambda s: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))
    try:
        worker.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    assert passes == [1]
