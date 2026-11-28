"""The game loop: the day clock, per-player progress, and the payloads the
play page needs.

State model:
  * The puzzles themselves are a file (puzzle.py); DailySchedule records
    which one each day plays, picked the first time the day is needed
    (puzzle_for): the oldest upvoted puzzle from the admin's queue, else a
    random one.
  * PuzzleProgress: one row per (player_id, date), holding the pair played,
    the guesses and the pour (game.py's state, as JSON).

Keyed on `puzzle_date` in the reset timezone (UTC+`PUZZLE_UTC_OFFSET_HOURS`,
default +2), so "today" rolls over at local midnight there, the same clock
as Halfle. A game going at the reset can still be finished for RESET_GRACE
afterwards (playing_date, is_open).

Besides real days, two kinds of stand-in date, far before launch, so they
never mix with the daily game or its stats:
  * review_key(n), 1900 on: the admin playing puzzle n on /admin.
  * PRACTICE_KEY: each player's one practice game, a random pair that is
    replaced by "New practice game" (new_practice).

The server enforces every rule (game.py); the client only draws. The
answers never reach the page before the game is over.
"""

import json
import logging
import os
import random
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, delete, select

import game
import puzzle
from cache import TTLCache
from models import DailySchedule, PuzzleProgress, PuzzleReview

log = logging.getLogger("daily")

PP = PuzzleProgress

REVIEW_BASE = date(1900, 1, 1)
REVIEW_END = date(2000, 1, 1)
PRACTICE_KEY = date(1899, 1, 1)

_rng = random.SystemRandom()


def review_key(n: int) -> date:
    return REVIEW_BASE + timedelta(days=n - 1)


def is_review_key(d: date) -> bool:
    return REVIEW_BASE <= d < REVIEW_END


def is_practice(d: date) -> bool:
    return d == PRACTICE_KEY


def is_daily(d: date) -> bool:
    return d >= REVIEW_END


def puzzle_date(session: Session, player_id: str, n: int | None = None, *,
                allow_n: bool = False) -> date:
    """The date whose puzzle to play: the player's current one (playing_date),
    or (for the admin: `allow_n`) puzzle `n`'s."""
    if allow_n and n is not None and n in puzzle.PUZZLES:
        return review_key(n)
    return playing_date(session, player_id)


# --- which puzzle a day plays ----------------------------------------------- #

def review_valid(review: PuzzleReview) -> bool:
    """False when the puzzle file has changed since it was reviewed (a rebuild)."""
    return puzzle.PUZZLES.get(review.puzzle_number) == (review.w1, review.w2)


def queue(session: Session) -> list[PuzzleReview]:
    """Upvoted puzzles no day has played yet, in the order the admin set
    (queue_pos), then any not placed yet, oldest vote first."""
    played = set(session.exec(select(DailySchedule.puzzle_number)).all())
    ups = session.exec(select(PuzzleReview).where(PuzzleReview.verdict == "up")).all()
    ups.sort(key=lambda r: (r.queue_pos is None, r.queue_pos or 0, r.reviewed_at))
    return [r for r in ups if r.puzzle_number not in played and review_valid(r)]


def _pick(session: Session) -> tuple[int, str]:
    """(puzzle number, source) for a day that has none yet."""
    q = queue(session)
    if q:
        return q[0].puzzle_number, "queue"
    down = {r.puzzle_number for r in session.exec(
        select(PuzzleReview).where(PuzzleReview.verdict == "down")).all() if review_valid(r)}
    played = set(session.exec(select(DailySchedule.puzzle_number)).all())
    every = set(puzzle.PUZZLES)
    # Never-played first; once every puzzle has had a day, repeats are allowed.
    pool = every - down - played
    if not pool:
        log.warning("every puzzle has had a day: repeating — run tools/build_puzzles.py --append",
                    extra={"alert": True})
        pool = (every - down) or every
    return _rng.choice(sorted(pool)), "random"


def replace_today(session: Session) -> DailySchedule | None:
    """Swap today's puzzle for the head of the queue (the admin's "Replace").
    Everyone's game on today's old puzzle is deleted, so they start the new
    one fresh, and the old puzzle's vote is dropped so it doesn't requeue.
    None (and nothing changes) when the queue is empty. Other workers keep
    the old puzzle cached for up to the TTL; a game started on it in that
    window is reset by get_progress once they catch up."""
    q = queue(session)
    if not q:
        return None
    d = current_puzzle_date()
    n = q[0].puzzle_number
    w1, w2 = puzzle.PUZZLES[n]
    row = session.get(DailySchedule, d)
    old = row.puzzle_number if row else None
    if row is None:
        row = DailySchedule(puzzle_date=d, puzzle_number=n, w1=w1, w2=w2, source="queue")
    else:
        row.puzzle_number, row.w1, row.w2, row.source = n, w1, w2, "queue"
    session.add(row)
    session.exec(delete(PuzzleProgress).where(PuzzleProgress.puzzle_date == d))
    if old is not None and old != n and (vote := session.get(PuzzleReview, old)) is not None:
        session.delete(vote)
    session.commit()
    session.refresh(row)
    clear_puzzle_cache()
    log.info("replaced the puzzle for %s: #%s -> #%s", d, old, n)
    return row


# {date: (n, (w1, w2))}, the same for every player, so a guess doesn't
# re-read the day's schedule row. A day's pick never changes except by the
# admin's Replace, which clears this in its own worker (cache.py); the others
# catch up within the TTL.
_puzzle_cache = TTLCache(ttl_seconds=60)


def clear_puzzle_cache() -> None:
    _puzzle_cache.clear()


def puzzle_for(session: Session, d: date) -> tuple[int, tuple[str, str]]:
    """(puzzle number, (w1, w2)) for a real day or a review key. A real day
    is looked up in DailySchedule, and picked (and saved) the first time it's
    asked for."""
    return _puzzle_cache.get_or_load(d, lambda: _load_puzzle(session, d))


def _load_puzzle(session: Session, d: date) -> tuple[int, tuple[str, str]]:
    if is_review_key(d):
        n = (d - REVIEW_BASE).days + 1
        return n, puzzle.PUZZLES[n]
    row = session.get(DailySchedule, d)
    if row is None:
        n, source = _pick(session)
        w1, w2 = puzzle.PUZZLES[n]
        session.add(DailySchedule(puzzle_date=d, puzzle_number=n, w1=w1, w2=w2, source=source))
        try:
            session.commit()
        except IntegrityError:  # another request picked this day first
            session.rollback()
        row = session.get(DailySchedule, d)
        log.info("daily puzzle for %s: #%s (%s)", d, row.puzzle_number, row.source)
    return row.puzzle_number, (row.w1, row.w2)


def day_number(d: date) -> int:
    """The "No." in the dateline and the share text: days since launch, from 1."""
    return (d - puzzle.EPOCH).days + 1


# --- the day clock ---------------------------------------------------------- #

RESET_OFFSET_HOURS = int(os.environ.get("PUZZLE_UTC_OFFSET_HOURS", "2"))
RESET_OFFSET = timedelta(hours=RESET_OFFSET_HOURS)


def _now_utc() -> datetime:
    """Wrapped so tests can monkeypatch the clock in one place."""
    return datetime.now(timezone.utc)


def current_puzzle_date(now: datetime | None = None) -> date:
    """The date whose puzzle is live right now, in the reset timezone."""
    return ((now or _now_utc()) + RESET_OFFSET).date()


def next_reset_at(now: datetime | None = None) -> datetime:
    """The next puzzle rollover, as a tz-aware UTC datetime."""
    now = now or _now_utc()
    local = now + RESET_OFFSET
    local_midnight = datetime.combine(
        local.date() + timedelta(days=1), time.min, tzinfo=timezone.utc
    )
    return local_midnight - RESET_OFFSET


def seconds_until_reset(now: datetime | None = None) -> float:
    now = now or _now_utc()
    return max(0.0, (next_reset_at(now) - now).total_seconds())


# How long after the reset a game from the day before can still be finished,
# so someone solving at 23:59 doesn't lose their puzzle.
RESET_GRACE = timedelta(hours=1)


def grace_date(now: datetime | None = None) -> date | None:
    """Yesterday, while it's within RESET_GRACE of the reset; otherwise None."""
    now = now or _now_utc()
    last_reset = next_reset_at(now) - timedelta(days=1)
    if now < last_reset + RESET_GRACE:
        return current_puzzle_date(now) - timedelta(days=1)
    return None


def is_open(d: date, now: datetime | None = None) -> bool:
    """Whether a page already showing day `d`'s puzzle can keep playing it:
    today's, or yesterday's during the grace period. Never a future day's."""
    return d == current_puzzle_date(now) or d == grace_date(now)


def playing_date(session: Session, player_id: str) -> date:
    """The day a fresh page load shows this player: today, unless they have
    an unfinished game from yesterday and the grace period is still running."""
    yesterday = grace_date()
    if yesterday is not None:
        progress = get_progress(session, player_id, yesterday)
        if progress and not progress.over:
            return yesterday
    return current_puzzle_date()


# --- progress --------------------------------------------------------------- #

def _pair_for_new_game(session: Session, d: date) -> tuple[int, tuple[str, str]]:
    if is_practice(d):
        return 0, game.random_pair(_rng)
    return puzzle_for(session, d)


def get_progress(
    session: Session,
    player_id: str,
    d: date,
    *,
    create: bool = False,
    for_update: bool = False,
) -> PuzzleProgress | None:
    """`for_update` takes a row lock so concurrent requests for the same
    (player, day) serialize instead of racing read-check-write: two fast
    Enters would otherwise both add a guess."""
    stmt = select(PP).where(PP.player_id == player_id, PP.puzzle_date == d)
    if for_update:
        stmt = stmt.with_for_update()
    progress = session.exec(stmt).first()
    if progress is not None and not is_practice(d) and (
            progress.puzzle_number, (progress.w1, progress.w2)) != puzzle_for(session, d):
        # A game on a puzzle the day no longer plays (the admin replaced it,
        # or the puzzle file was rebuilt): drop it, so the player starts the
        # day's puzzle fresh.
        session.delete(progress)
        session.commit()
        progress = None
    if progress is None and create:
        n, (w1, w2) = _pair_for_new_game(session, d)
        progress = PP(player_id=player_id, puzzle_date=d, puzzle_number=n, w1=w1, w2=w2)
        session.add(progress)
        try:
            session.commit()
            session.refresh(progress)
        except IntegrityError:
            session.rollback()
            progress = get_progress(session, player_id, d, for_update=for_update)
    return progress


def load_state(progress: PuzzleProgress | None) -> dict:
    if progress is None:
        return game.new_state()
    g = json.loads(progress.guesses_json or "[[], []]")
    return {"guesses": [list(g[0]), list(g[1])],
            "pour": json.loads(progress.pour_json) if progress.pour_json else None}


def _save(session: Session, progress: PuzzleProgress, state: dict) -> None:
    words = (progress.w1, progress.w2)
    progress.guesses_json = json.dumps(state["guesses"])
    progress.pour_json = json.dumps(state["pour"]) if state["pour"] else None
    progress.over, progress.won = game.outcome(state, words)
    progress.updated_at = datetime.now(timezone.utc)
    if progress.over and progress.completed_at is None:
        progress.completed_at = progress.updated_at
    session.add(progress)
    session.commit()


def play_state(session: Session, player_id: str, d: date) -> dict:
    """Everything the play page draws (game.view, plus which puzzle and day)."""
    progress = get_progress(session, player_id, d, create=is_practice(d))
    if progress is not None:
        n, words = progress.puzzle_number, (progress.w1, progress.w2)
    else:
        n, words = puzzle_for(session, d)
    state = load_state(progress)
    mode = "practice" if is_practice(d) else "review" if is_review_key(d) else "daily"
    out = game.view(state, words)
    out.update({
        "mode": mode,
        "n": n,
        # The "No." shown: the day's number, or the puzzle's own in review.
        "number": day_number(d) if mode == "daily" else n,
        "date": d.isoformat() if mode == "daily" else None,
        # Whether any guess was ever sent: the first one fires `puzzle-started`.
        "started": progress is not None and game.total_guesses(state) > 0,
        "seconds_until_reset": round(seconds_until_reset()),
        # Yesterday's puzzle in the grace period: the next one is already live.
        "new_puzzle_ready": mode == "daily" and d < current_puzzle_date(),
    })
    return out


def guess(session: Session, player_id: str, d: date, word: str) -> dict:
    """Play one guess. Returns {"result": game.guess()'s dict, "state"}."""
    progress = get_progress(session, player_id, d, create=True, for_update=True)
    state = load_state(progress)
    words = (progress.w1, progress.w2)
    finished_before = progress.over
    result = game.guess(state, words, word)
    if result["ok"]:
        _save(session, progress, state)
        # The game's first ending, for analytics (`puzzle-finished`).
        result["first_finish"] = progress.over and not finished_before
    return {"result": result, "state": play_state(session, player_id, d)}


def pour(session: Session, player_id: str, d: date, row: int) -> dict:
    """Use the game's one pour. Returns {"result": game.pour()'s dict, "state"}."""
    progress = get_progress(session, player_id, d, for_update=True)
    if progress is None:
        return {"result": {"ok": False, "reason": "not_ready"}, "state": play_state(session, player_id, d)}
    state = load_state(progress)
    result = game.pour(state, (progress.w1, progress.w2), row)
    if result["ok"]:
        _save(session, progress, state)
    return {"result": result, "state": play_state(session, player_id, d)}


def new_practice(session: Session, player_id: str) -> dict:
    """Throw away this player's practice game and start another."""
    session.exec(delete(PP).where(PP.player_id == player_id, PP.puzzle_date == PRACTICE_KEY))
    session.commit()
    return play_state(session, player_id, PRACTICE_KEY)


# --- stats ------------------------------------------------------------------ #

def _streaks(solved_days: set[date], today: date) -> tuple[int, int]:
    """(current, best) runs of consecutive solved days. The current streak
    survives until today's puzzle ends: if today has no solve yet, it counts
    back from yesterday."""
    cursor = today if today in solved_days else today - timedelta(days=1)
    current = 0
    while cursor in solved_days:
        current += 1
        cursor -= timedelta(days=1)

    best = run = 0
    prev = None
    for d in sorted(solved_days):
        run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
        best = max(best, run)
        prev = d
    return current, best


def player_stats(session: Session, player_id: str, *, today: date | None = None) -> dict:
    """One player's lifetime stats, from their own daily games. Only finished
    games count as played."""
    today = today or current_puzzle_date()
    rows = session.exec(
        select(PP.puzzle_date, PP.won)
        .where(PP.player_id == player_id, PP.over == True,  # noqa: E712
               PP.puzzle_date >= puzzle.EPOCH)  # not review, practice or pre-launch tests
    ).all()
    solved_days = {d for d, won in rows if won}
    current, best = _streaks(solved_days, today)
    return {
        "played": len(rows),
        "solved": len(solved_days),
        "solve_pct": round(100 * len(solved_days) / len(rows)) if rows else 0,
        "current_streak": current,
        "best_streak": best,
    }


# Below this many other finishers, "better than X%" is mostly noise.
MIN_OTHERS_TO_COMPARE = 5


def _standing(won: bool, guesses_json: str) -> tuple:
    """How a finished game ranks; lower is better. Solving beats not solving,
    then fewer guesses in total. All losses tie."""
    if not won:
        return (1,)
    g = json.loads(guesses_json or "[[], []]")
    return (0, len(g[0]) + len(g[1]))


def comparison(session: Session, player_id: str, d: date) -> dict | None:
    """How this player's finished game on day `d` compares with the other
    finishers', or None when there's nothing worth showing: the player hasn't
    finished, too few others have, or they beat nobody.

    A solver nobody beat gets {"tied_top_pct": share of the others who tied,
    rounded up so a tie is never 0%}. Everyone else gets {"better_than_pct":
    share of the others they strictly beat, rounded down so 100 means they
    beat everyone}."""
    rows = session.exec(
        select(PP.player_id, PP.won, PP.guesses_json)
        .where(PP.puzzle_date == d, PP.over == True)  # noqa: E712
    ).all()
    mine = next((_standing(*r[1:]) for r in rows if r[0] == player_id), None)
    others = [_standing(*r[1:]) for r in rows if r[0] != player_id]
    if mine is None or len(others) < MIN_OTHERS_TO_COMPARE:
        return None
    beaten = sum(mine < other for other in others)
    tied = sum(mine == other for other in others)
    if mine[0] == 0 and tied and beaten + tied == len(others):
        return {"tied_top_pct": -(-100 * tied // len(others))}
    pct = 100 * beaten // len(others)
    return {"better_than_pct": pct} if pct else None
