"""Background worker: scheduled pull feeds, notification delivery, digests and
alert notifications.

    python -m app.worker            # loop forever (docker-compose service "worker")
    python -m app.worker --once     # one pass, e.g. from an external scheduler

It connects as the same least-privilege role as the API (DATABASE_URL,
capacity_app) and uses only the worker_* SECURITY DEFINER functions plus the
request-identity path (app.begin_request / begin_worker_context), so every
load is subject to the same row-level security as a person's upload. Several
workers can run side by side: feeds and messages are leased with
FOR UPDATE SKIP LOCKED.

Nothing happens until a tenant admin enables a feed or a person turns a
notification on.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import time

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


def run_once(pool, settings: Settings, alerts: bool = True) -> dict:
    from . import feeds, notify

    out: dict = {}
    for name, job in (("feeds", lambda: len(feeds.run_due_feeds(pool, settings))),
                      ("alerts", lambda: notify.scan_alerts(pool, settings) if alerts else 0),
                      ("digests", lambda: notify.run_digests(pool, settings)),
                      ("delivery", lambda: notify.deliver_pending(pool, settings))):
        try:
            out[name] = job()
        except Exception as exc:  # noqa: BLE001 - keep the other jobs running
            log.warning("%s job failed: %s", name, type(exc).__name__)
            out[name] = "error"
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--once", action="store_true", help="run one pass and exit")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = settings_from_env()
    pool = create_pool(settings.database_url, settings.db_pool_max, settings.notify_max_idle_days)
    pool.wait()
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    try:
        # Tested before each pass (RC11-13d): a TERM during the sleep ran one more pass.
        while not stop["now"]:
            res = run_once(pool, settings)
            log.info("worker pass %s", res)
            if args.once or stop["now"]:
                break
            for _ in range(max(settings.worker_poll_seconds, 5)):
                if stop["now"]:
                    break
                time.sleep(1)
    finally:
        pool.close()


if __name__ == "__main__":  # pragma: no cover
    main()
