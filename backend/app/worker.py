"""Background worker: scheduled pull feeds, notification delivery, digests and
alert notifications, and once an hour the deletion of old records.

    python -m app.worker            # loop forever (docker-compose service "worker")
    python -m app.worker --once     # one pass, e.g. from an external scheduler

It connects as the same least-privilege role as the API (DATABASE_URL,
capacity_app) and uses only the worker_* SECURITY DEFINER functions plus the
request-identity path (app.begin_request / begin_worker_context), so every
load is subject to the same row-level security as a person's upload. Several
workers can run side by side: feeds and messages are leased with
FOR UPDATE SKIP LOCKED.

Feed pulls run on their own threads (FEEDS_WORKERS, default 2), at most one per
tenant, each bounded by FEEDS_TOTAL_SECONDS: alerts, digests and message delivery
never wait behind a slow feed server (review RA12-2).

Nothing happens until a tenant admin enables a feed or a person turns a
notification on.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from .config import Settings, integration_settings
from .db import create_pool

log = logging.getLogger("capacity.worker")


def settings_from_env() -> Settings:
    env = os.environ.get("APP_ENV", "production").strip().lower()
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL must be set")
    return Settings(env=env, auth_disabled=False, database_url=dsn, db_pool_max=int(os.environ.get("DB_POOL_MAX", 4)),
                    **integration_settings(env))


class FeedRunner:
    """Runs claimed feeds on a small thread pool, never more at once than it has threads.
    The claim (app.worker_claim_feeds) already gives at most one feed per tenant and skips
    tenants with a pull still running."""

    def __init__(self, pool, settings: Settings):
        self.pool, self.settings = pool, settings
        self.size = max(settings.feeds_workers, 1)
        self._ex = ThreadPoolExecutor(max_workers=self.size, thread_name_prefix="feed")
        self._running: dict[Future, dict] = {}       # run -> its claim
        self._lock = threading.Lock()

    def start_due(self) -> int:
        """Claim as many feeds as there are free threads and start them; does not wait."""
        from . import feeds

        with self._lock:
            self._running = {f: c for f, c in self._running.items() if not f.done()}
            free = self.size - len(self._running)
            if free <= 0:
                return 0
            claimed = feeds.claim_feeds(self.pool, free)
            for f in claimed:
                self._running[self._ex.submit(feeds.run_claimed, self.pool, self.settings, f)] = f
            return len(claimed)

    def wait(self) -> None:
        for f in list(self._running):
            f.result()

    def close(self, wait_seconds: float = 5.0) -> None:
        """Stop within a container's stop grace period (review on #133). Runs not started are
        cancelled and their claims handed back. Runs still going after ``wait_seconds`` keep
        their claim (no second run starts while they finish, see ``join``); if the process is killed, the
        lease expires and the feed is due again, with any "Run now" still recorded."""
        from . import feeds

        with self._lock:
            items = list(self._running.items())
        self._ex.shutdown(wait=False, cancel_futures=True)
        until = time.monotonic() + wait_seconds
        for fut, claim in items:
            if fut.cancelled():
                feeds.release_claim(self.pool, claim)
                continue
            try:
                fut.result(timeout=max(until - time.monotonic(), 0.0))
            except Exception:  # noqa: BLE001 - still running past the wait, or run_claimed logged it
                pass

    def join(self) -> None:
        """Wait for the runs still going (each bounded by FEEDS_TOTAL_SECONDS)."""
        self._ex.shutdown(wait=True)


def run_once(pool, settings: Settings, alerts: bool = True, runner: FeedRunner | None = None) -> dict:
    from . import feeds, notify

    out: dict = {}
    feed_job = runner.start_due if runner else (lambda: len(feeds.run_due_feeds(pool, settings)))
    for name, job in (("feeds", feed_job),
                      ("alerts", lambda: notify.scan_alerts(pool, settings) if alerts else 0),
                      ("digests", lambda: notify.run_digests(pool, settings)),
                      ("delivery", lambda: notify.deliver_pending(pool, settings))):
        try:
            out[name] = job()
        except Exception as exc:  # noqa: BLE001 - keep the other jobs running
            log.warning("%s job failed: %s", name, type(exc).__name__)
            out[name] = "error"
    return out


CLEAN_UP_EVERY_SECONDS = 3600


def clean_up(pool) -> None:
    """Delete records past the time they are kept (periods in migration 031)."""
    try:
        with pool.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = '10min'")   # many rows at once; nobody waits for it (spec 0014)
            log.info("old records deleted %s", conn.execute("SELECT * FROM app.worker_delete_old_records()").fetchone())
    except Exception as exc:  # noqa: BLE001 - the other jobs go on; tried again in an hour
        log.warning("clean-up failed: %s", type(exc).__name__)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--once", action="store_true", help="run one pass and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = settings_from_env()
    pool = create_pool(settings.database_url, settings.db_pool_max, settings.notify_max_idle_days,
                       settings.db_query_seconds)
    pool.wait()
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    runner = None if args.once else FeedRunner(pool, settings)
    next_clean_up = 0.0
    try:
        # Tested before each pass (RC11-13d): a TERM during the sleep ran one more pass.
        while not stop["now"]:
            res = run_once(pool, settings, runner=runner)
            log.info("worker pass %s", res)
            if not stop["now"] and time.monotonic() >= next_clean_up:
                clean_up(pool)
                next_clean_up = time.monotonic() + CLEAN_UP_EVERY_SECONDS
            if args.once or stop["now"]:
                break
            for _ in range(max(settings.worker_poll_seconds, 5)):
                if stop["now"]:
                    break
                time.sleep(1)
    finally:
        if runner:
            runner.close()
            runner.join()       # Python waits for these threads anyway; they still need the pool
        pool.close()


if __name__ == "__main__":  # pragma: no cover
    main()
