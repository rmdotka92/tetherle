"""Database models for Tetherle."""

from datetime import date, datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel, UniqueConstraint


class PuzzleProgress(SQLModel, table=True):
    """A player's game on one puzzle. Keyed by the anonymous player id (see
    identity.py) + puzzle date, so progress survives a refresh and follows
    the account across devices once logged in. One row per (player, date);
    created on the player's first guess, then updated in place.

    Real days are dates from launch on. Two kinds of stand-in date sit far
    before them (daily.py): the admin's review of puzzle n, and each player's
    one practice game. The pair played is stored on the row (w1, w2), so a
    practice game, which has no puzzle number, works the same way.
    """

    __tablename__ = "puzzle_progress"
    __table_args__ = (
        UniqueConstraint("player_id", "puzzle_date", name="uq_puzzle_progress"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    player_id: str = Field(index=True)
    puzzle_date: date = Field(index=True)
    # The puzzle file's number (puzzle.py); 0 for a practice game.
    puzzle_number: int
    w1: str
    w2: str
    # JSON list of two lists: the guesses on Word 1, then on Word 2.
    guesses_json: str = Field(default="[[], []]")
    # The pour, once used (game.pour's record as JSON); None until then.
    pour_json: Optional[str] = Field(default=None)
    won: bool = Field(default=False)
    over: bool = Field(default=False)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # When the game ended.
    completed_at: Optional[datetime] = Field(default=None)


class AppUser(SQLModel, table=True):
    """One row per account. `account_id` is the dharamgames account
    (login.dharamgames.com) it belongs to; for accounts made through the
    central login, `id` is the same value.

    Logging in re-points the device's anonymous `pid` cookie (see
    identity.py) at `canonical_player_id`, so every player_id-keyed table
    (PuzzleProgress) picks up the account's data with no changes of its own.
    See auth.py for the login handshake.
    """

    __tablename__ = "app_user"

    id: str = Field(primary_key=True)
    # The central account's id. Only empty for a row from before the central
    # login, until its owner next logs in (matched by email, see auth.py).
    account_id: Optional[str] = Field(default=None, index=True, unique=True)
    email: str = Field(index=True)
    canonical_player_id: str = Field(index=True, unique=True)
    # "ADMIN" | "USER" | "PAID_USER" | "SPECIAL_USER". Set at login time from
    # ADMIN_EMAIL / SpecialAccessEmail (see auth.py); PAID_USER is never set
    # here — that's a future billing integration's job.
    status: str = Field(default="USER")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_login_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SpecialAccessEmail(SQLModel, table=True):
    """One row per friend/family email granted SPECIAL_USER status on login
    (see auth._status_for_email). Seeded from the SPECIAL_USER_EMAILS env var
    (auth.seed_special_access_from_env). Removing a row only stops *future*
    logins from being upgraded — AppUser.status only ever upgrades.
    """

    __tablename__ = "special_access_email"

    email: str = Field(primary_key=True)  # normalized: stripped + lowercased
    note: Optional[str] = Field(default=None)
    added_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeletedAccount(SQLModel, table=True):
    """One row per deleted account (see accounts.py) — just the two random
    ids, no email. Restoring a backup brings deleted accounts
    back; `python accounts.py --reapply-deletions` deletes them again from
    this list."""

    __tablename__ = "deleted_account"

    user_id: str = Field(primary_key=True)  # the former AppUser.id
    player_id: str  # the former AppUser.canonical_player_id
    deleted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PuzzleReview(SQLModel, table=True):
    """The admin's verdict on one puzzle file (admin.py). "up" puts it in the
    queue for the next free day; "down" keeps it out of the daily rotation.
    The queue runs in `queue_pos` order (set when the admin reorders it), and
    upvotes without a position yet follow, oldest vote first. `w1`/`w2`
    record what the puzzle was when it was reviewed: tools/build_puzzles.py
    renumbers everything on a rebuild, and a review whose puzzle has changed
    since is ignored (daily.review_valid)."""

    __tablename__ = "puzzle_review"

    puzzle_number: int = Field(primary_key=True)
    verdict: str
    w1: str
    w2: str
    reviewed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    queue_pos: int | None = None


class DailySchedule(SQLModel, table=True):
    """Which puzzle file each day plays. Written the first time a day's puzzle
    is needed (daily.puzzle_for) and never changed after, so everyone gets the
    same puzzle all day. `source` is "queue" (an upvoted puzzle) or "random"."""

    __tablename__ = "daily_schedule"

    puzzle_date: date = Field(primary_key=True)
    puzzle_number: int = Field(index=True)
    w1: str
    w2: str
    source: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DailyStats(SQLModel, table=True):
    """Per-day player totals for the admin stats page (see stats.py). Written
    once a day is over, from puzzle_progress, so the numbers survive the
    nightly retention job (retention.py) trimming old anonymous rows.

    `d1_returned` / `d7_returned` stay NULL until the following day / week has
    also finished; stats.ensure_summaries() recomputes the row then."""

    __tablename__ = "daily_stats"

    puzzle_date: date = Field(primary_key=True)
    players: int = Field(default=0)       # distinct players who made a move
    new_players: int = Field(default=0)   # no puzzle_progress row on any earlier day
    logged_in: int = Field(default=0)     # player_id is an account's canonical id
    signups: int = Field(default=0)       # app_user rows created during that puzzle day
    d1_returned: Optional[int] = Field(default=None)  # of `players`, played the next day
    d7_returned: Optional[int] = Field(default=None)  # of `players`, played 7 days later
    computed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DailyPuzzleStats(SQLModel, table=True):
    """The day's puzzle outcome totals for the admin stats page; one row per
    day. Written alongside DailyStats."""

    __tablename__ = "daily_puzzle_stats"

    puzzle_date: date = Field(primary_key=True)
    puzzle_number: Optional[int] = Field(default=None)
    w1: str = Field(default="")
    w2: str = Field(default="")
    players: int = Field(default=0)     # made at least one guess
    won: int = Field(default=0)
    lost_w1: int = Field(default=0)     # out of guesses on Word 1
    lost_w2: int = Field(default=0)     # out of guesses on Word 2
    unfinished: int = Field(default=0)  # started, never finished
    poured: int = Field(default=0)      # used the pour (any outcome)
    # Sums over winners, for the averages.
    won_w1_guesses: int = Field(default=0)
    won_w2_guesses: int = Field(default=0)
    # JSON list: guesses_dist[i] = wins in (2 + i) guesses in total, the last
    # entry everything above (length stats.DIST_BUCKETS).
    guesses_dist_json: str = Field(default="[]")
    # Median seconds from the first guess to the winning one (the row is
    # created on the first guess, so time spent before it isn't counted).
    median_solve_seconds: Optional[int] = Field(default=None)
