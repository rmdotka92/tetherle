"""Nightly maintenance: the `jobs` service in docker-compose.yaml runs this.

Once a day at RETENTION_HOUR_UTC (default 4 = 04:00 UTC, an hour after the
03:00 backup) it runs retention.run(). A plain sleep loop, like
backup/schedule.sh, rather than cron (cron jobs don't see the container's
environment variables).

Monitoring: RETENTION_HEALTHCHECK_URL (a second healthchecks.io check) gets
/start, then success or /fail, so a run that's missed or broken emails you.
A failure is also logged as an error (→ Sentry). The loop survives a failed
run, so tomorrow's still happens.
"""

import logging
import os
import time
import urllib.request

from sqlmodel import Session

import observability
import retention
from database import engine

HOUR = int(os.environ.get("RETENTION_HOUR_UTC", "4"))
HEALTHCHECK_URL = os.environ.get("RETENTION_HEALTHCHECK_URL", "").strip().rstrip("/")

log = logging.getLogger("jobs")


def _ping(suffix: str = "", body: str = "") -> None:
    if not HEALTHCHECK_URL:
        return
    try:
        urllib.request.urlopen(HEALTHCHECK_URL + suffix, data=body.encode() or None, timeout=10)
    except OSError as exc:  # monitoring must never break the job itself
        log.warning("healthcheck ping failed: %s", exc)


def seconds_until(hour: int, now: float) -> float:
    wait = (hour * 3600 - now % 86400) % 86400
    return wait or 86400


def run_once() -> None:
    _ping("/start")
    try:
        with Session(engine) as session:
            result = retention.run(session)
    except Exception as exc:
        log.exception("retention job failed")
        _ping("/fail", f"{type(exc).__name__}: {exc}")
        return
    _ping("", str(result))


def main() -> None:
    observability.setup_logging()
    observability.init_sentry()
    log.info("jobs: retention scheduled daily at %02d:00 UTC", HOUR)
    while True:
        time.sleep(seconds_until(HOUR, time.time()))
        run_once()


if __name__ == "__main__":
    main()
