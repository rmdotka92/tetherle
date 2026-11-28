"""
Anonymous per-device player identity.

A random id is minted on first visit and stored in a signed `pid` cookie.
It's the stable key that PlayerPref rows (and, later, user accounts) hang off
of. Device-bound by nature — clearing cookies starts a fresh identity, which
is acceptable until real accounts exist.

Wire-up: install `player_id_middleware` on the app. It puts the resolved id on
`request.state.player_id` for every request and sets the cookie on the way out
when a new id was minted. Endpoints just read `request.state.player_id`.

Renewal. A browser keeps the cookie for COOKIE_MAX_AGE from when it was last
*sent*, and browsers never tell the server when that was. So the cookie
carries its own issue time ([player_id, issued_at]); once that's older than
RENEW_AFTER the middleware sends it again with a fresh year, at most once a
month per player. Without this the cookie died a year after the first visit,
however often the player came back. Cookies from before this change hold
just the id and count as due for renewal.
"""

import os
import time
import uuid

from itsdangerous import BadSignature, URLSafeSerializer

from config import SECRET_KEY

COOKIE_NAME = "pid"
COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year (Chrome caps any cookie at 400 days)
RENEW_AFTER = 60 * 60 * 24 * 30  # re-send the cookie when it's older than this
_SALT = "tetherle-player-id"

# The app-wide key (config.py), with this cookie's own salt.
_serializer = URLSafeSerializer(SECRET_KEY, salt=_SALT)

# Cookie is marked Secure only when the app knows it's served over HTTPS.
_COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"


def _read(raw: str | None) -> tuple[str | None, float | None]:
    """(player_id, issued_at) from a cookie value; issued_at is None for a
    cookie from before renewal existed, player_id None if invalid."""
    if not raw:
        return None, None
    try:
        value = _serializer.loads(raw)
    except BadSignature:
        return None, None
    if isinstance(value, str) and value:
        return value, None
    if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and value[0] and isinstance(value[1], (int, float))):
        return value[0], value[1]
    return None, None


def _decode(raw: str | None) -> str | None:
    return _read(raw)[0]


def resolve(request) -> tuple[str, bool]:
    """Return (player_id, send_cookie): send_cookie when the id is new or the
    cookie is due for renewal."""
    existing, issued_at = _read(request.cookies.get(COOKIE_NAME))
    if existing:
        due = issued_at is None or time.time() - issued_at > RENEW_AFTER
        return existing, due
    return uuid.uuid4().hex, True


def mint_new() -> str:
    """A fresh anonymous player id, unrelated to any existing one. Used on
    logout so a device stops writing into the account's data once signed out
    (see auth.py's /api/auth/logout)."""
    return uuid.uuid4().hex


def set_cookie(response, player_id: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        _serializer.dumps([player_id, int(time.time())]),
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_COOKIE_SECURE,
    )


async def player_id_middleware(request, call_next):
    # Static assets and health probes don't need an identity; skip so we don't
    # reissue the cookie on every CSS/JS/image request or uptime check.
    # Nor do calls from the login site (/internal/, see sso.py).
    if (request.url.path.startswith(("/static", "/internal/"))
            or request.url.path == "/healthz"):
        return await call_next(request)

    player_id, send_cookie = resolve(request)
    request.state.player_id = player_id
    response = await call_next(request)
    # Read request.state.player_id again rather than closing over the local
    # above: a route (e.g. /sso/callback, /api/auth/logout) may have
    # switched the effective id mid-request and already set its own `pid`
    # cookie on `response` — re-reading here means we respect that instead of
    # clobbering it back to the anonymous id resolved at the top.
    if send_cookie and request.state.player_id == player_id:
        set_cookie(response, player_id)
    return response
