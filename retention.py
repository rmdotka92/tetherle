"""Nightly data retention for players without an account.

Policy (same as City Wordle): personal stats are account-only, so an
anonymous player's games are only needed while they're recent. Every night,
anonymous puzzle_progress rows whose puzzle day is older than RETENTION_DAYS
(30) are deleted (for practice and review games, which sit on stand-in dates,
the last time they were played counts instead), in batches of BATCH_SIZE rows so no single transaction
holds locks for long.

"Anonymous" = a player_id that isn't any account's canonical_player_id.
Account rows are never touched here; they go only when the account is
deleted. Before deleting, each affected day is frozen into the admin stats
summary tables (stats.ensure_summaries), so /admin/stats keeps its numbers.

Run by `jobs.py` (the `jobs` service in docker-compose.yaml) at 04:00 UTC,
after the 03:00 backup, so whatever is deleted is still in that night's
backup. By hand:

    python retention.py --dry-run   # count what would go, delete nothing
    python retention.py
"""

import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func
from sqlmodel import Session, select

import observability
import stats
from daily import REVIEW_END, current_puzzle_date
from database import engine
from models import AppUser, PuzzleProgress

RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))
BATCH_SIZE = 5000
# Below this a player's "yesterday" could vanish mid-streak.
MIN_RETENTION_DAYS = 8

log = logging.getLogger("retention")

PP = PuzzleProgress


def _anonymous(player_id_column):
    return player_id_column.not_in(select(AppUser.canonical_player_id))


def run(session: Session, *, today: date | None = None, dry_run: bool = False) -> dict:
    if RETENTION_DAYS < MIN_RETENTION_DAYS:
        raise RuntimeError(f"RETENTION_DAYS must be at least {MIN_RETENTION_DAYS}")
    today = today or current_puzzle_date()
    cutoff = today - timedelta(days=RETENTION_DAYS)  # puzzle days before this go
    # updated_at is a timezone-less UTC column.
    idle_since = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).replace(tzinfo=None)
    old_daily = (PP.puzzle_date >= REVIEW_END) & (PP.puzzle_date < cutoff)
    old_other = (PP.puzzle_date < REVIEW_END) & (PP.updated_at < idle_since)
    old_rows = (old_daily | old_other) & _anonymous(PP.player_id)

    if dry_run:
        result = {"progress_rows": session.exec(select(func.count()).select_from(PP).where(old_rows)).one()}
        log.info("retention dry run: would delete %s", result, extra={"dry_run": True, **result})
        return result

    # Freeze the admin stats (stats.py) for every day about to lose rows.
    days = session.exec(select(PP.puzzle_date).where(old_rows, PP.puzzle_date >= REVIEW_END).distinct()).all()
    stats.ensure_summaries(session, sorted(days), today=today)

    deleted_rows = 0
    while True:
        ids = session.exec(select(PP.id).where(old_rows).limit(BATCH_SIZE)).all()
        if not ids:
            break
        session.exec(delete(PP).where(PP.id.in_(ids)))
        session.commit()
        deleted_rows += len(ids)

    result = {"progress_rows": deleted_rows}
    log.info(
        "retention: deleted %d anonymous game rows from before %s", deleted_rows, cutoff,
        extra=result,
    )
    return result


def main() -> int:
    observability.setup_logging()
    observability.init_sentry()
    with Session(engine) as session:
        run(session, dry_run="--dry-run" in sys.argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
