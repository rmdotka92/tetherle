"""Accounts: who is logged in on this device.

Logging in happens at login.dharamgames.com (sso.py has the handshake). This
module turns its answer, {account_id, email, session_id}, into an AppUser
row and our own cookies.

Two cookies come out of a successful login:
  * `pid` (identity.py) — set to the account's durable `canonical_player_id`,
    so every existing player_id-keyed table/route picks up the account's data
    unchanged. This is the one that matters for gameplay.
  * `ld_user` (this module) — a small signed, httponly cookie carrying
    {user_id, email} for SSR display (the account icon, /login's "logged in
    as ..." state), plus `sid`, the central session this login came from.
    Never trusted for anything sensitive. Renewed like `pid` (see
    identity.py): it carries its issue time `iat`, and
    login_cookie_middleware re-sends it once that's over a month old, so an
    active player stays logged in instead of being logged out a year after
    logging in.

Staying in step with the login site. The cookie also carries `chk`, when the
central session was last checked. Once that's over CHECK_AFTER (12 hours)
old, login_cookie_middleware asks the login site whether the session still
exists (sso.session_active). If it has ended ("log out everywhere", or a
logout on another game) this device is logged out here too, exactly like
pressing Log out. If the login site can't be reached the player stays
logged in and the question is asked again a few minutes later.

Statuses (AppUser.status) are assigned from two email allowlists below and
only ever upgraded on login, never downgraded — so a PAID_USER set by a
future billing integration isn't reset by a plain login.
"""

import logging
import os
import time
from datetime import datetime, timezone

from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

import identity
import sso
from config import SECRET_KEY
from models import AppUser, SpecialAccessEmail

log = logging.getLogger("auth")

COOKIE_NAME = "ld_user"
COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year, matches identity.py's pid cookie
_SALT = "tetherle-account"

# How often a logged-in device's central session is checked, and how soon to
# ask again when the login site couldn't be reached.
CHECK_AFTER = 12 * 60 * 60
CHECK_RETRY = 10 * 60

# The app-wide key (config.py), same as identity.py, but a distinct salt so
# the two signed cookies can't be swapped for one another.
_serializer = URLSafeSerializer(SECRET_KEY, salt=_SALT)

_COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

# No shared secret with the login site (sso.py) -> login is cleanly disabled:
# the icon is hidden and /login shows a "not available" message.
AUTH_ENABLED = sso.ENABLED

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "").strip().lower()

# Legacy: SPECIAL_USER_EMAILS used to be the only way to grant special access
# and required editing the VPS's env and restarting. It's now only a one-time
# seed for the SpecialAccessEmail table (see seed_special_access_from_env) —
# ongoing grants happen from the /admin page instead (see admin.py).
SPECIAL_USER_EMAILS = {
    e.strip().lower()
    for e in os.environ.get("SPECIAL_USER_EMAILS", "").split(",")
    if e.strip()
}

_STATUS_RANK = {"USER": 0, "SPECIAL_USER": 1, "PAID_USER": 1, "ADMIN": 2}


def _status_for_email(session: Session, email: str) -> str:
    email = (email or "").strip().lower()
    if ADMIN_EMAIL and email == ADMIN_EMAIL:
        return "ADMIN"
    if session.get(SpecialAccessEmail, email):
        return "SPECIAL_USER"
    return "USER"


def seed_special_access_from_env(session: Session) -> None:
    """Copy any legacy SPECIAL_USER_EMAILS env entries into the DB table on
    startup, so switching to the admin-managed list doesn't drop anyone who
    was already granted access via the env var. Idempotent — safe every boot."""
    changed = False
    for email in SPECIAL_USER_EMAILS:
        if not session.get(SpecialAccessEmail, email):
            session.add(SpecialAccessEmail(email=email, note="seeded from SPECIAL_USER_EMAILS env var"))
            changed = True
    if changed:
        session.commit()


def list_special_access(session: Session) -> list[SpecialAccessEmail]:
    return list(
        session.exec(
            select(SpecialAccessEmail).order_by(SpecialAccessEmail.added_at)
        ).all()
    )


def add_special_access(session: Session, email: str, note: str | None = None) -> SpecialAccessEmail:
    email = (email or "").strip().lower()
    row = session.get(SpecialAccessEmail, email)
    if row is None:
        row = SpecialAccessEmail(email=email, note=(note or "").strip() or None)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def remove_special_access(session: Session, email: str) -> bool:
    email = (email or "").strip().lower()
    row = session.get(SpecialAccessEmail, email)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True


def get_or_create_app_user(
    session: Session, account_id: str, email: str, current_player_id: str
) -> tuple[AppUser, bool]:
    """The AppUser for a dharamgames account that just logged in.

    Found by `account_id`, else by email among rows that have no account_id
    yet (accounts from before the central login), else made new. First login
    here: adopt the device's current anonymous player_id as the account's
    permanent one, so any progress already made carries over. Later logins:
    keep the stored canonical_player_id, refresh email/last_login_at, and
    only ever upgrade status (never downgrade — a PAID_USER stays PAID_USER
    on a plain login).

    Returns (user, is_new)."""
    email = (email or "").strip().lower()
    now = datetime.now(timezone.utc)

    def find() -> AppUser | None:
        user = session.exec(select(AppUser).where(AppUser.account_id == account_id)).first()
        if user is None:
            user = session.exec(
                select(AppUser).where(AppUser.account_id.is_(None),
                                      func.lower(AppUser.email) == email)
            ).first()
        return user

    user = find()
    is_new = user is None
    if user is None:
        # A device still carrying another account's id (that account's
        # session ended elsewhere) must not hand it to this one.
        taken = session.exec(
            select(AppUser).where(AppUser.canonical_player_id == current_player_id)
        ).first()
        user = AppUser(
            id=account_id,
            account_id=account_id,
            email=email,
            canonical_player_id=identity.mint_new() if taken else current_player_id,
            status=_status_for_email(session, email),
            created_at=now,
            last_login_at=now,
        )
    else:
        user.account_id = account_id
        user.email = email
        user.last_login_at = now
        allowlisted = _status_for_email(session, email)
        if _STATUS_RANK.get(allowlisted, 0) > _STATUS_RANK.get(user.status, 0):
            user.status = allowlisted
    session.add(user)
    try:
        session.commit()
    except IntegrityError:
        # The same account logging in on two devices at the same moment: the
        # other request made the row first.
        session.rollback()
        user = find()
        if user is None:
            raise
        is_new = False
    session.refresh(user)
    return user, is_new


def entitlement_status(session: Session, player_id: str) -> str:
    """The AppUser.status of the account this device is logged into, found
    by reversing the pid -> canonical_player_id link (see
    get_or_create_app_user). "ANONYMOUS" if this player_id isn't linked to
    any account — either never logged in, or logged out (see
    identity.mint_new, used by /api/auth/logout)."""
    user = session.exec(
        select(AppUser).where(AppUser.canonical_player_id == player_id)
    ).first()
    return user.status if user else "ANONYMOUS"


def is_logged_in(session: Session, player_id: str) -> bool:
    """Whether this device is currently linked to any account, any status —
    as opposed to playing anonymously. Gates account-only features: personal
    stats are shown only to logged-in players (see app.py's /api/daily/stats),
    since anonymous games are deleted after RETENTION_DAYS (retention.py)."""
    return entitlement_status(session, player_id) != "ANONYMOUS"


def _read_account_cookie(request) -> dict | None:
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        return None
    try:
        value = _serializer.loads(raw)
    except BadSignature:
        return None
    if not isinstance(value, dict) or "user_id" not in value or "email" not in value:
        return None
    return value


def get_account(request) -> dict | None:
    """{"user_id", "email"} from the ld_user cookie, or None. SSR display
    only — never used to authorize a write."""
    value = _read_account_cookie(request)
    return {"user_id": value["user_id"], "email": value["email"]} if value else None


def _sets_cookie(response, name: str) -> bool:
    return any(v.startswith(f"{name}=".encode()) for k, v in response.raw_headers
               if k == b"set-cookie")


def log_out(response) -> str:
    """Leave this device anonymous: drop ld_user and give it a fresh player
    id, so it stops writing into the account's data. Returns the new id (a
    route sets request.state.player_id to it, see identity.py)."""
    clear_cookie(response)
    fresh_player_id = identity.mint_new()
    identity.set_cookie(response, fresh_player_id)
    return fresh_player_id


async def login_cookie_middleware(request, call_next):
    """Keeps a logged-in device's ld_user cookie in order:

      * checks the central session once it's CHECK_AFTER since the last
        check, and logs the device out here if that session has ended;
      * re-sends the cookie once it's older than identity.RENEW_AFTER (or
        predates the `iat` field), keeping an active player logged in.

    Leaves alone any response that sets or clears the cookie itself (login,
    logout)."""
    path = request.url.path
    if path.startswith(("/static", "/internal/")) or path == "/healthz":
        return await call_next(request)
    value = _read_account_cookie(request)
    if value is None:
        return await call_next(request)

    now = time.time()
    chk = value.get("chk")
    ended = False
    if AUTH_ENABLED and not (isinstance(chk, (int, float)) and now - chk <= CHECK_AFTER):
        active = await run_in_threadpool(sso.session_active, value.get("sid"))
        if active is False:
            ended = True
        elif active is True:
            chk = now
        else:  # couldn't ask: stay logged in, ask again in CHECK_RETRY
            chk = now - CHECK_AFTER + CHECK_RETRY

    if ended and request.method == "GET" and not path.startswith("/api/"):
        # Load the page again as an anonymous visitor, so it doesn't show
        # "logged in" one last time.
        target = path + (f"?{request.url.query}" if request.url.query else "")
        response = RedirectResponse(target, status_code=302)
        response.headers["Cache-Control"] = "no-store"
        log_out(response)
        sso.mark_checked(response)  # the session just ended: no silent check now
        return response

    response = await call_next(request)
    if _sets_cookie(response, COOKIE_NAME):
        return response
    if ended:
        log_out(response)
        sso.mark_checked(response)
        return response
    iat = value.get("iat")
    renew = not (isinstance(iat, (int, float)) and now - iat <= identity.RENEW_AFTER)
    if renew or chk != value.get("chk"):
        set_cookie(response, value["user_id"], value["email"], value.get("sid"),
                   checked_at=chk, issued_at=None if renew else iat)
    return response


def set_cookie(response, user_id: str, email: str, session_id: str | None,
               checked_at: float | None = None, issued_at: float | None = None) -> None:
    """`session_id` is the central session (sso.py). `checked_at` and
    `issued_at` default to now, which is right for a fresh login."""
    now = int(time.time())
    response.set_cookie(
        COOKIE_NAME,
        _serializer.dumps({
            "user_id": user_id, "email": email, "sid": session_id,
            "chk": int(checked_at) if checked_at is not None else now,
            "iat": int(issued_at) if issued_at is not None else now,
        }),
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_COOKIE_SECURE,
    )


def clear_cookie(response) -> None:
    response.delete_cookie(COOKIE_NAME)
