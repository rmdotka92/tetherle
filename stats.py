"""Player statistics for the admin stats page (/admin/stats), as in Halfle.

Everything comes from tables the game already writes — puzzle_progress,
daily_schedule, app_user — so there's no extra tracking and nothing new for
the privacy policy. Finished days are frozen into the daily_stats /
daily_puzzle_stats summary tables the first time the stats page asks for
them (and by retention.py, before it deletes a day's anonymous rows); today
is always computed live and never stored. Keep at least the last 8 days of
rows, since the 7-day return figure needs them.
"""

import json
import statistics
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import exists, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, delete, select

from daily import RESET_OFFSET, REVIEW_END, current_puzzle_date, grace_date
from models import AppUser, DailyPuzzleStats, DailySchedule, DailyStats, PuzzleProgress

PP = PuzzleProgress

# Guesses-used distribution for winners, both words together: 2 (each word
# first time) up to 11 (6 + 5); bucket i is 2 + i guesses.
MIN_GUESSES = 2
DIST_BUCKETS = 10


def _day_bounds_utc(d: date) -> tuple[datetime, datetime]:
    """The UTC instants a puzzle day starts and ends (the reset is at local
    midnight in the PUZZLE_UTC_OFFSET_HOURS timezone)."""
    start = datetime.combine(d, time.min, tzinfo=timezone.utc) - RESET_OFFSET
    return start, start + timedelta(days=1)


def _returned(session: Session, d: date, later: date) -> int:
    """Of the players on day `d`, how many also played on day `later`."""
    other = aliased(PuzzleProgress)
    return session.exec(
        select(func.count(func.distinct(PP.player_id))).where(
            PP.puzzle_date == d,
            exists().where(other.player_id == PP.player_id, other.puzzle_date == later),
        )
    ).one()


def compute_day(session: Session, d: date, *, today: date | None = None) -> dict:
    """Day-level totals for `d`. Return figures are None until that later day
    has finished."""
    today = today or current_puzzle_date()
    on_day = PP.puzzle_date == d

    players = session.exec(select(func.count(func.distinct(PP.player_id))).where(on_day)).one()

    earlier = aliased(PuzzleProgress)
    new_players = session.exec(
        select(func.count(func.distinct(PP.player_id))).where(
            on_day,
            ~exists().where(earlier.player_id == PP.player_id, earlier.puzzle_date < d,
                            earlier.puzzle_date >= REVIEW_END),  # the admin's review play
        )
    ).one()

    logged_in = session.exec(
        select(func.count(func.distinct(PP.player_id))).where(
            on_day, PP.player_id.in_(select(AppUser.canonical_player_id))
        )
    ).one()

    # created_at is a timezone-less UTC column (SQLite and Postgres alike), so
    # compare against naive UTC bounds.
    start, end = (t.replace(tzinfo=None) for t in _day_bounds_utc(d))
    signups = session.exec(
        select(func.count()).select_from(AppUser)
        .where(AppUser.created_at >= start, AppUser.created_at < end)
    ).one()

    d1 = d + timedelta(days=1)
    d7 = d + timedelta(days=7)
    return {
        "puzzle_date": d,
        "players": players,
        "new_players": new_players,
        "logged_in": logged_in,
        "signups": signups,
        "d1_returned": _returned(session, d, d1) if d1 < today else None,
        "d7_returned": _returned(session, d, d7) if d7 < today else None,
    }


def compute_puzzle(session: Session, d: date) -> dict:
    """Outcome totals for day `d`'s puzzle. One row per player, so this reads
    them all."""
    sched = session.get(DailySchedule, d)
    out = {
        "puzzle_date": d,
        "puzzle_number": sched.puzzle_number if sched else None,
        "w1": sched.w1 if sched else "",
        "w2": sched.w2 if sched else "",
        "players": 0, "won": 0, "lost_w1": 0, "lost_w2": 0, "unfinished": 0, "poured": 0,
        "won_w1_guesses": 0, "won_w2_guesses": 0,
        "guesses_dist": [0] * DIST_BUCKETS,
        "median_solve_seconds": None,
    }
    secs = []
    for won, over, guesses_json, pour_json, created, completed in session.exec(
        select(PP.won, PP.over, PP.guesses_json, PP.pour_json, PP.created_at, PP.completed_at)
        .where(PP.puzzle_date == d)
    ).all():
        g = json.loads(guesses_json or "[[], []]")
        if not g[0]:
            continue  # a row with no guess yet
        out["players"] += 1
        if pour_json:
            out["poured"] += 1
        if not over:
            out["unfinished"] += 1
            continue
        if not won:
            out["lost_w2" if g[1] else "lost_w1"] += 1
            continue
        out["won"] += 1
        out["won_w1_guesses"] += len(g[0])
        out["won_w2_guesses"] += len(g[1])
        out["guesses_dist"][min(max(len(g[0]) + len(g[1]) - MIN_GUESSES, 0), DIST_BUCKETS - 1)] += 1
        if created and completed:
            secs.append(max(0.0, (completed - created).total_seconds()))
    if secs:
        out["median_solve_seconds"] = round(statistics.median(secs))
    return out


# --- summaries --------------------------------------------------------- #

def _needs_refresh(row: DailyStats | None, d: date, today: date) -> bool:
    if row is None:
        return True
    if row.d1_returned is None and d + timedelta(days=1) < today:
        return True
    if row.d7_returned is None and d + timedelta(days=7) < today:
        return True
    return False


def _store(session: Session, day: dict, puz: dict) -> None:
    d = day["puzzle_date"]
    session.exec(delete(DailyPuzzleStats).where(DailyPuzzleStats.puzzle_date == d))
    session.exec(delete(DailyStats).where(DailyStats.puzzle_date == d))
    session.add(DailyStats(**day))
    fields = {k: v for k, v in puz.items() if k != "guesses_dist"}
    session.add(DailyPuzzleStats(**fields, guesses_dist_json=json.dumps(puz["guesses_dist"])))
    try:
        session.commit()
    except IntegrityError:
        # Another worker summarised the same day at the same moment; its rows
        # are identical, so keep them.
        session.rollback()


def ensure_summaries(session: Session, days: list[date], *, today: date | None = None) -> None:
    """Write (or refresh) the summary rows for each finished day in `days`.
    Today, future days and yesterday during the reset grace period are
    skipped — they aren't over yet."""
    today = today or current_puzzle_date()
    grace = grace_date()
    for d in days:
        if d >= today or d == grace:
            continue
        if _needs_refresh(session.get(DailyStats, d), d, today):
            _store(session, compute_day(session, d, today=today), compute_puzzle(session, d))


def _puzzle_row_dict(row: DailyPuzzleStats) -> dict:
    data = row.model_dump(exclude={"guesses_dist_json"})
    data["guesses_dist"] = json.loads(row.guesses_dist_json or "[]") or [0] * DIST_BUCKETS
    return data


def stats_window(session: Session, num_days: int, *, today: date | None = None) -> dict:
    """Everything the stats page shows for the last `num_days` days, newest
    first: finished days from the summary tables; today computed live, and
    yesterday too until its last games can't change any more."""
    today = today or current_puzzle_date()
    days = [today - timedelta(days=i) for i in range(num_days)]
    ensure_summaries(session, days, today=today)

    past = [d for d in days if d < today]
    stored_days = {
        r.puzzle_date: r.model_dump()
        for r in session.exec(select(DailyStats).where(DailyStats.puzzle_date.in_(past))).all()
    }
    stored_puzzles = {
        r.puzzle_date: _puzzle_row_dict(r)
        for r in session.exec(select(DailyPuzzleStats).where(DailyPuzzleStats.puzzle_date.in_(past))).all()
    }

    grace = grace_date()
    day_rows, puzzle_rows = [], []
    for d in days:
        if d == today or d == grace:
            live = d == today
            day_rows.append({**compute_day(session, d, today=today), "live": live})
            puzzle_rows.append({**compute_puzzle(session, d), "live": live})
        else:
            day_rows.append({**stored_days[d], "live": False})
            puzzle_rows.append({**stored_puzzles[d], "live": False})
    return {"today": today, "days": day_rows, "puzzles": puzzle_rows}
