"""A logged-in player's own data: download it (GDPR Art. 15) from the /login
page, and delete it (Art. 17) when the login site says the account is gone.

Who is asking is decided by the signed `pid` cookie alone — the same id every
account-only feature trusts (auth.entitlement_status). `ld_user` is display
only and never consulted here.

Deleting. Players delete their dharamgames account on its own page
(login.dharamgames.com/account). The login site then calls this game's
/internal/account-deleted (app.py), which runs delete_by_account_id: one
database transaction deletes the account's puzzle_progress rows and the
app_user row, and adds a deleted_account row holding just the two ids. If
that fails the call answers 500 and the login site calls again later.

deleted_account is the "deleted list" for backups: restoring an older backup
brings deleted accounts back, so after any restore run

    python accounts.py --reapply-deletions

It holds only random ids (no email), so it's kept indefinitely.
"""

import json
import logging
import sys
from datetime import datetime, timezone

from sqlalchemy import delete
from sqlmodel import Session, select

from models import AppUser, DeletedAccount, PuzzleProgress

log = logging.getLogger("accounts")


def current_user(session: Session, player_id: str) -> AppUser | None:
    """The account this device is logged into, or None if anonymous."""
    return session.exec(
        select(AppUser).where(AppUser.canonical_player_id == player_id)
    ).first()


def export_data(session: Session, user: AppUser) -> dict:
    """Everything stored about the account, as one JSON-ready dict."""
    rows = session.exec(
        select(PuzzleProgress)
        .where(PuzzleProgress.player_id == user.canonical_player_id)
        .order_by(PuzzleProgress.puzzle_date)
    ).all()
    puzzles = []
    for r in rows:
        row = r.model_dump(mode="json", exclude={"id", "player_id", "guesses_json", "pour_json"})
        row["guesses"] = json.loads(r.guesses_json)
        row["pour"] = json.loads(r.pour_json) if r.pour_json else None
        puzzles.append(row)
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "site": "tetherle.com",
        "account": user.model_dump(mode="json"),
        "daily_puzzles": puzzles,
    }


def _delete_rows(session: Session, player_id: str) -> dict:
    return {
        "daily_puzzles": session.exec(
            delete(PuzzleProgress).where(PuzzleProgress.player_id == player_id)
        ).rowcount
    }


def delete_account(session: Session, user: AppUser) -> dict:
    """Delete the account and all its game data (see the module docstring).
    Any database error propagates after an error log (Sentry), with the
    app_user row intact so a repeated call finishes the job."""
    user_id, pid = user.id, user.canonical_player_id
    try:
        counts = _delete_rows(session, pid)
        session.exec(delete(AppUser).where(AppUser.id == user_id))
        if session.get(DeletedAccount, user_id) is None:
            session.add(DeletedAccount(user_id=user_id, player_id=pid))
        session.commit()
    except Exception:
        session.rollback()
        log.error("account deletion: database rows were not deleted (user_id=%s)",
                  user_id, exc_info=True)
        raise

    # The ids are random and also kept in deleted_account; logged so a deletion
    # made after the last backup can still be re-applied if the database is lost.
    log.info("account deleted", extra={"user_id": user_id, "player_id": pid, **counts})
    return counts


def delete_by_account_id(session: Session, account_id: str) -> bool:
    """Delete the account that belongs to this dharamgames account. False if
    there's none (never played here, or already deleted)."""
    user = session.exec(select(AppUser).where(AppUser.account_id == account_id)).first()
    if user is None:
        return False
    delete_account(session, user)
    return True


def reapply_deletions(session: Session) -> int:
    """Delete again every account in deleted_account — for after restoring a
    backup that predates some deletions. Returns how many accounts still had
    rows."""
    found = 0
    for gone in session.exec(select(DeletedAccount)).all():
        counts = _delete_rows(session, gone.player_id)
        users = session.exec(delete(AppUser).where(AppUser.id == gone.user_id)).rowcount
        if users or any(counts.values()):
            found += 1
    session.commit()
    return found


def main() -> int:
    import observability
    from database import engine

    observability.setup_logging()
    if "--reapply-deletions" not in sys.argv:
        print("usage: python accounts.py --reapply-deletions", file=sys.stderr)
        return 2
    with Session(engine) as session:
        found = reapply_deletions(session)
        total = len(session.exec(select(DeletedAccount)).all())
    print(json.dumps({"deleted_accounts": total, "had_rows_again": found}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
