"""Single sign-on through login.dharamgames.com (the dharamgames-login repo).

This game has no login of its own. A player logs in at login.dharamgames.com
with an email code, and this module is the game's side of that:

  1. `login_redirect()` sends the browser to LOGIN_URL/sso/authorize with a
     random `state`, remembered in a short-lived signed cookie (`ld_sso`)
     together with the page to come back to.
  2. The login site sends the browser back to /sso/callback (app.py) with a
     one-time `code` and the same `state`.
  3. `exchange_code()` swaps the code, server to server, for
     {account_id, email, session_id}. Only this server knows the secret.
  4. About every 12 hours auth.py asks `session_active()` whether that
     central session still exists (logged out everywhere, or on another game).

Silent sign-in. A visitor who isn't logged in here is sent to the login site
once with `prompt=none`: someone already logged in at dharamgames (through
another game) comes back logged in without typing anything, everyone else
comes straight back with `error=login_required`. The `dg_checked` cookie
then stops further checks for 12 hours. See `wants_silent_check()`.

Deleting an account happens at the login site, which then calls this game's
/internal/account-deleted. `verify_webhook()` checks that call's signature.

Settings (.env):
  LOGIN_URL         the login site, default https://login.dharamgames.com
  SSO_CLIENT_ID     this game's id there, default "tetherle"
  CLIENT_SECRET_<ID> the shared secret, the same variable name and value as
                    on the login droplet (e.g. CLIENT_SECRET_TETHERLE).
                    Unset or too short -> login is cleanly off.
  SITE_URL          this site's own address; the callback is SITE_URL/sso/callback
                    and must be listed for this client in the login site's
                    clients.py.

Written to be copied into the other games: only the cookie name and the two
defaults above are Tetherle's.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from config import SECRET_KEY

log = logging.getLogger("sso")

LOGIN_URL = os.environ.get("LOGIN_URL", "https://login.dharamgames.com").strip().rstrip("/")
CLIENT_ID = os.environ.get("SSO_CLIENT_ID", "tetherle").strip()
SITE_URL = os.environ.get("SITE_URL", "https://tetherle.com").strip().rstrip("/")
REDIRECT_URI = SITE_URL + "/sso/callback"
ACCOUNT_URL = LOGIN_URL + "/account"

MIN_SECRET_LENGTH = 32  # the login site ignores shorter ones too (its clients.py)
_secret = os.environ.get(f"CLIENT_SECRET_{CLIENT_ID.upper()}", "").strip()
SECRET = _secret if len(_secret) >= MIN_SECRET_LENGTH else ""
if _secret and not SECRET:
    log.error("CLIENT_SECRET_%s is shorter than %d characters: login is off",
              CLIENT_ID.upper(), MIN_SECRET_LENGTH)
ENABLED = bool(SECRET)

STATE_COOKIE = "ld_sso"
STATE_MAX_AGE = 10 * 60  # long enough to type an email and a code
CHECKED_COOKIE = "dg_checked"
CHECKED_MAX_AGE = 12 * 60 * 60
# Added to the address when the browser came back without the state cookie
# (cookies blocked): stops the silent check from redirecting again and again.
NO_COOKIE_PARAM = "dg"

TIMEOUT = 5  # seconds, for the two server-to-server calls
WEBHOOK_MAX_AGE = 300  # seconds a signed call from the login site stays valid

# The game's own pages. Legal pages, /api/*, /static, /healthz and the admin
# page never trigger the silent check.
SILENT_PATHS = frozenset({"/", "/practice", "/about"})
_BOT = re.compile(r"bot|crawl|spider|slurp|preview|monitor|curl|wget|python|headless|lighthouse",
                  re.IGNORECASE)

_COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="tetherle-sso-state")


def safe_next(path: str | None) -> str:
    """`path` if it's a plain path on this site, else the home page."""
    if (not path or len(path) > 500 or not path.startswith("/") or path.startswith("//")
            or "\\" in path or any(ord(c) < 32 for c in path)):
        return "/"
    return path


def _cookie(response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax",
                        secure=_COOKIE_SECURE)


def login_redirect(next_path: str = "/", silent: bool = False) -> RedirectResponse:
    """Send the browser to the login site. `silent` asks only "is this
    browser already logged in?" and never shows the login page."""
    state = secrets.token_urlsafe(24)
    params = {"client": CLIENT_ID, "redirect_uri": REDIRECT_URI, "state": state}
    if silent:
        params["prompt"] = "none"
    response = RedirectResponse(f"{LOGIN_URL}/sso/authorize?{urlencode(params)}", status_code=302)
    response.headers["Cache-Control"] = "no-store"
    _cookie(response, STATE_COOKIE,
            _serializer.dumps({"s": state, "n": safe_next(next_path), "q": bool(silent)}),
            STATE_MAX_AGE)
    return response


def read_state(request, state: str) -> dict | None:
    """What login_redirect() remembered ({"n": next, "q": silent, ...}), if
    the browser's cookie is valid and matches the `state` that came back."""
    raw = request.cookies.get(STATE_COOKIE)
    if not raw or not state:
        return None
    try:
        value = _serializer.loads(raw, max_age=STATE_MAX_AGE)
    except BadSignature:  # also covers an expired one
        return None
    if not isinstance(value, dict) or not isinstance(value.get("s"), str):
        return None
    if not hmac.compare_digest(value["s"].encode(), state.encode()):
        return None
    return value


def clear_state(response) -> None:
    response.delete_cookie(STATE_COOKIE)


def mark_checked(response) -> None:
    """No silent check for the next 12 hours."""
    _cookie(response, CHECKED_COOKIE, "1", CHECKED_MAX_AGE)


def wants_silent_check(request, logged_in: bool) -> bool:
    if not ENABLED or logged_in or request.method != "GET":
        return False
    if request.url.path not in SILENT_PATHS:
        return False
    if request.cookies.get(CHECKED_COOKIE) or NO_COOKIE_PARAM in request.query_params:
        return False
    agent = request.headers.get("user-agent", "")
    if not agent or _BOT.search(agent):
        return False
    # A browser opening a page, not a script or a prefetch.
    if "text/html" not in request.headers.get("accept", ""):
        return False
    return "prefetch" not in request.headers.get("sec-purpose", request.headers.get("purpose", ""))


def logout_url(return_to: str | None = None) -> str:
    """Where the browser goes after this game's own logout: the login site
    ends its session too and sends the player back."""
    params = {"client": CLIENT_ID, "return": return_to or SITE_URL + "/"}
    return f"{LOGIN_URL}/sso/logout?{urlencode(params)}"


# ---- server-to-server calls ----------------------------------------------- #

def _post(path: str, payload: dict, timeout: float) -> tuple[int, dict]:
    """POST JSON with this game's id and secret. Returns (status, body).
    Raises OSError-ish on network trouble."""
    basic = base64.b64encode(f"{CLIENT_ID}:{SECRET}".encode()).decode()
    request = urllib.request.Request(
        LOGIN_URL + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/json",
            # The login site sits behind Cloudflare, which turns away
            # Python's default "Python-urllib" user agent.
            "User-Agent": f"{CLIENT_ID}-sso/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read(10_000)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(10_000)
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    return status, body if isinstance(body, dict) else {}


def exchange_code(code: str) -> dict | None:
    """Swap the one-time code from /sso/callback for
    {"account_id", "email", "session_id"}. None if it's refused or the login
    site can't be reached (logged, as nobody can log in then)."""
    if not ENABLED or not code or len(code) > 200:
        return None
    try:
        status, body = _post("/sso/token", {"code": code, "redirect_uri": REDIRECT_URI}, TIMEOUT)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        log.error("sso: can't reach the login site to exchange a code: %s", e)
        return None
    if status == 401:
        log.error("sso: the login site refused this game's secret (CLIENT_SECRET_%s)",
                  CLIENT_ID.upper())
        return None
    if status != 200:
        log.warning("sso: code refused (%s %s)", status, body.get("error"))
        return None
    if not all(isinstance(body.get(k), str) and body[k]
               for k in ("account_id", "email", "session_id")):
        log.error("sso: the login site's answer is missing fields")
        return None
    return {k: body[k] for k in ("account_id", "email", "session_id")}


def session_active(session_id: str | None, timeout: float = 3) -> bool | None:
    """Whether the central session still exists. None when the login site
    can't be asked right now (the caller keeps the player logged in)."""
    if not session_id:
        return False
    try:
        status, body = _post("/sso/session-status", {"session_id": session_id}, timeout)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        log.warning("sso: can't reach the login site to check a session: %s", e)
        return None
    if status != 200 or not isinstance(body.get("active"), bool):
        log.warning("sso: session check answered %s", status)
        return None
    return body["active"]


# ---- the deletion webhook --------------------------------------------------- #

def sign(timestamp: str, body: bytes) -> str:
    """The signature the login site puts on its calls (its deletions.py):
    hex HMAC-SHA256 of "<timestamp>.<body>", keyed with this game's secret."""
    return hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify_webhook(timestamp: str | None, signature: str | None, body: bytes) -> bool:
    if not ENABLED or not timestamp or not signature:
        return False
    try:
        age = time.time() - int(timestamp)
    except ValueError:
        return False
    if not -60 <= age <= WEBHOOK_MAX_AGE:
        return False
    return hmac.compare_digest(sign(timestamp, body).encode(), signature.encode())
