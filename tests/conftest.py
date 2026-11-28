"""Test fixtures: point the app at a throwaway SQLite file and give each test
a clean schema. Same setup as City Wordle's tests."""

import os
import tempfile

os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-for-production-0123456789")
# Account login: a shared secret with the login site, so auth.AUTH_ENABLED is
# true in tests. The login site is never contacted: tests stand in for its
# answers (see the `central` fixture below).
os.environ["SSO_CLIENT_ID"] = "tetherle"
os.environ["CLIENT_SECRET_TETHERLE"] = "test-only-client-secret-0123456789abcdef"
os.environ["LOGIN_URL"] = "https://login.example.test"
os.environ["SITE_URL"] = "https://tetherle.com"
os.environ.setdefault("ADMIN_EMAIL", "admin@example.com")
os.environ.setdefault("ADMIN_TOKEN", "test-admin-token")
os.environ.setdefault("SPECIAL_USER_EMAILS", "friend@example.com")
# The TestClient speaks http, so a Secure-flagged cookie would never come back.
os.environ["COOKIE_SECURE"] = "false"
# Never report test errors to a real Sentry project, whatever .env says.
os.environ["SENTRY_DSN"] = ""
os.environ["RATE_LIMIT_MODE"] = "enforce"
_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.environ["DATABASE_URL"] = f"sqlite:///{_db_path}"

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlmodel import Session, SQLModel
from starlette.testclient import TestClient

import app as app_module
import daily
import identity
import puzzle
import ratelimit
import sso
from database import engine
from models import AppUser

# A fixed "now" well inside the puzzle calendar, so tests don't depend on the date.
NOW = datetime.combine(puzzle.EPOCH, datetime.min.time(), tzinfo=timezone.utc).replace(hour=12)


@pytest.fixture(autouse=True)
def fresh_db():
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    daily.clear_puzzle_cache()  # it would outlive the dropped tables
    yield
    SQLModel.metadata.drop_all(engine)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(daily, "_now_utc", lambda: NOW)


@pytest.fixture(autouse=True)
def clean_buckets():
    ratelimit.buckets.reset()
    yield
    ratelimit.buckets.reset()


# The domain the TestClient files the app's own cookies under. A cookie a
# test plants must use it too, or the browser would hold two of that name.
COOKIE_DOMAIN = "testserver.local"


@pytest.fixture
def client():
    """A browser that has already had its silent sign-in check (sso.py), so
    opening a page doesn't redirect to the login site. Tests of that use
    `fresh_client`."""
    with TestClient(app_module.app) as c:
        c.cookies.set(sso.CHECKED_COOKIE, "1", domain=COOKIE_DOMAIN)
        yield c


@pytest.fixture
def fresh_client():
    """A browser opening pages like a real one (Accept: text/html), with no
    sign-in cookies yet."""
    with TestClient(app_module.app, headers={"accept": "text/html"}) as c:
        yield c


class Central:
    """Stands in for login.dharamgames.com's two server-to-server answers."""

    def __init__(self):
        self.codes: dict[str, dict] = {}  # one-time code -> /sso/token answer
        self.ended: set[str] = set()  # session ids that are over
        self.reachable = True
        self.asked: list[str] = []  # session ids asked about

    def exchange_code(self, code):
        return self.codes.pop(code, None)

    def session_active(self, session_id, timeout=3):
        self.asked.append(session_id)
        if not self.reachable:
            return None
        return bool(session_id) and session_id not in self.ended


@pytest.fixture
def central(monkeypatch):
    c = Central()
    monkeypatch.setattr(sso, "exchange_code", c.exchange_code)
    monkeypatch.setattr(sso, "session_active", c.session_active)
    return c


def redirect_query(response, path: str) -> dict:
    """The query of a redirect to the login site's `path`."""
    assert response.status_code == 302, response.status_code
    url = urlparse(response.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://login.example.test" + path
    return {k: v[0] for k, v in parse_qs(url.query).items()}


def authorize_query(response) -> dict:
    return redirect_query(response, "/sso/authorize")


def sso_login(client, central, account_id="acc-1", email="player@example.com",
              session_id="sess-1"):
    """Log `client` in the real way: /login, then back through /sso/callback
    with a code the fake login site accepts. Returns the callback's response."""
    state = authorize_query(client.get("/login", follow_redirects=False))["state"]
    code = f"code-{account_id}-{len(central.codes)}"
    central.codes[code] = {"account_id": account_id, "email": email, "session_id": session_id}
    return client.get("/sso/callback", params={"code": code, "state": state},
                      follow_redirects=False)




@pytest.fixture
def today_puzzle() -> tuple[str, str]:
    """Today's (w1, w2), picked (and saved) here, so the requests that follow
    play the same pair."""
    with Session(engine) as s:
        return daily.puzzle_for(s, daily.current_puzzle_date())[1]


def player_id(client) -> str:
    client.get("/api/daily")  # ensure a pid cookie exists
    return identity._decode(client.cookies.get(identity.COOKIE_NAME))


@pytest.fixture
def log_in():
    """Make a TestClient's current pid belong to a logged-in account,
    bypassing the real login flow. Usage: log_in(client)."""

    def _log_in(client):
        pid = player_id(client)
        with Session(engine) as s:
            s.add(AppUser(id=f"test-account-{pid}", email=f"{pid}@example.com",
                          canonical_player_id=pid, status="USER"))
            s.commit()
        return pid

    return _log_in


def guess(client, word: str, **params):
    """POST one guess; returns the JSON answer ({"result", "state"})."""
    r = client.post("/api/daily/guess", json={"word": word}, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def pour(client, row: int, **params):
    r = client.post("/api/daily/pour", json={"row": row}, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def a_miss_word(words: tuple[str, str]) -> str:
    """A listed word that is neither answer."""
    for w in ("crane", "sound", "pilot", "badge"):
        if w not in words:
            return w
    raise AssertionError


def win(client, words: tuple[str, str], extra: int = 0, **params):
    """Solve both words: `extra` wrong guesses on Word 1 first."""
    miss = [w for w in ("crane", "sound", "pilot", "badge", "fjord") if w not in words]
    for w in miss[:extra]:
        guess(client, w, **params)
    guess(client, words[0], **params)
    return guess(client, words[1], **params)


def lose(client, words: tuple[str, str], **params):
    """Run out of tries on Word 1."""
    miss = [w for w in ("crane", "sound", "pilot", "badge", "fjord", "lymph", "query") if w not in words]
    r = None
    for w in miss[:6]:
        r = guess(client, w, **params)
    return r
