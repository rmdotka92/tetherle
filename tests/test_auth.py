"""Account login through login.dharamgames.com (sso.py, auth.py): the
redirect to the login site, the callback, the silent sign-in check, the
12-hourly session check and logging out. The login site itself is the
`central` fixture (conftest.py): no network."""

import time

import pytest
from sqlmodel import Session, select
from starlette.testclient import TestClient

import app as app_module
import auth
import daily
import sso
from conftest import COOKIE_DOMAIN, authorize_query, player_id, sso_login, win
from database import engine
from models import AppUser


def finish_today(client):
    """Win today's puzzle (a finished game counts as played)."""
    with Session(engine) as session:
        words = daily.puzzle_for(session, daily.current_puzzle_date())[1]
    win(client, words)


def _old_check(client, hours=13):
    """Make the browser's ld_user cookie look last checked `hours` ago."""
    value = auth._serializer.loads(client.cookies.get(auth.COOKIE_NAME))
    value["chk"] = int(time.time()) - hours * 3600
    client.cookies.delete(auth.COOKIE_NAME)
    client.cookies.set(auth.COOKIE_NAME, auth._serializer.dumps(value), domain=COOKIE_DOMAIN)


# ---- logging in ------------------------------------------------------------

def test_login_sends_a_logged_out_player_to_the_login_site(client):
    r = client.get("/login", follow_redirects=False)
    q = authorize_query(r)
    assert q["client"] == "tetherle"
    assert q["redirect_uri"] == "https://tetherle.com/sso/callback"
    assert len(q["state"]) >= 20 and "prompt" not in q
    assert sso.STATE_COOKIE in r.cookies


def test_first_login_adopts_the_device_id(client, central):
    pid = player_id(client)
    r = sso_login(client, central)
    assert r.status_code == 302 and r.headers["location"] == "/"
    with Session(engine) as s:
        user = s.get(AppUser, "acc-1")
        assert user.account_id == "acc-1" and user.canonical_player_id == pid
    assert "player@example.com" in client.get("/login").text
    assert client.get("/api/daily/stats").json()["logged_in"] is True


def test_logged_in_page_order(client, central):
    sso_login(client, central)
    html = client.get("/login").text
    assert html.count("Back to the game") == 1
    assert (html.index("Log out") < html.index("Back to the game")
            < html.index("Your data &amp; account deletion") < html.index('class="footer-spacer"'))
    # Deleting happens at the dharamgames account page.
    assert 'href="https://login.example.test/account"' in html
    assert "delete-form" not in html


@pytest.mark.parametrize("params", [
    {"code": "code-x", "state": "not-the-state"},
    {"code": "code-x"},
    {},
])
def test_callback_without_the_right_state_logs_nobody_in(client, central, params):
    authorize_query(client.get("/login", follow_redirects=False))
    central.codes["code-x"] = {"account_id": "acc-1", "email": "p@example.com",
                               "session_id": "sess-1"}
    r = client.get("/sso/callback", params=params, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?dg=0"
    assert auth.COOKIE_NAME not in client.cookies
    assert "code-x" in central.codes  # never sent to the login site
    with Session(engine) as s:
        assert s.exec(select(AppUser)).all() == []


def test_a_refused_code_logs_nobody_in(client, central):
    state = authorize_query(client.get("/login", follow_redirects=False))["state"]
    r = client.get("/sso/callback", params={"code": "wrong", "state": state},
                   follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert auth.COOKIE_NAME not in client.cookies


def test_a_state_works_only_once(client, central):
    state = authorize_query(client.get("/login", follow_redirects=False))["state"]
    central.codes["c1"] = {"account_id": "acc-1", "email": "p@example.com", "session_id": "s"}
    central.codes["c2"] = {"account_id": "acc-2", "email": "q@example.com", "session_id": "s"}
    client.get("/sso/callback", params={"code": "c1", "state": state}, follow_redirects=False)
    r = client.get("/sso/callback", params={"code": "c2", "state": state}, follow_redirects=False)
    assert r.headers["location"] == "/?dg=0" and "c2" in central.codes


def test_stats_follow_the_account_to_another_device(client, central):
    sso_login(client, central)
    finish_today(client)
    with TestClient(app_module.app) as phone:
        assert phone.get("/api/daily/stats").json()["logged_in"] is False
        sso_login(phone, central, session_id="sess-phone")
        assert phone.get("/api/daily/stats").json()["played"] == 1
    with Session(engine) as s:
        assert len(s.exec(select(AppUser)).all()) == 1


def test_games_played_before_signing_up_join_the_account(client, central):
    finish_today(client)
    sso_login(client, central)
    assert client.get("/api/daily/stats").json()["played"] == 1


def test_an_account_from_before_the_central_login_is_matched_by_email(client, central):
    with Session(engine) as s:
        s.add(AppUser(id="old-supabase-sub", email="Player@Example.com",
                      canonical_player_id="old-pid", status="PAID_USER"))
        s.commit()
    sso_login(client, central)
    with Session(engine) as s:
        user = s.exec(select(AppUser)).one()
        assert (user.id, user.account_id, user.status) == ("old-supabase-sub", "acc-1", "PAID_USER")
    assert player_id(client) == "old-pid"


def test_a_second_account_on_the_same_device_gets_its_own_player_id(client, central):
    pid = player_id(client)
    sso_login(client, central)
    # The first account's session ended elsewhere, but the pid cookie is still its own.
    client.cookies.delete(auth.COOKIE_NAME)
    sso_login(client, central, account_id="acc-2", email="other@example.com")
    with Session(engine) as s:
        assert s.get(AppUser, "acc-1").canonical_player_id == pid
        assert s.get(AppUser, "acc-2").canonical_player_id != pid


def test_admin_and_special_emails_get_their_status(client, central):
    sso_login(client, central, "a", "admin@example.com")
    client.cookies.delete(auth.COOKIE_NAME)
    sso_login(client, central, "f", "Friend@example.com")
    with Session(engine) as s:
        assert s.get(AppUser, "a").status == "ADMIN"
        assert s.get(AppUser, "f").status == "SPECIAL_USER"


def test_next_can_only_be_a_path_on_this_site():
    assert sso.safe_next("/about?x=1") == "/about?x=1"
    for bad in ("https://evil.example/", "//evil.example", "/\\evil.example", "faq", "", None):
        assert sso.safe_next(bad) == "/"


# ---- silent sign-in ----------------------------------------------------------

def test_first_visit_checks_the_login_site_once(fresh_client, central):
    q = authorize_query(fresh_client.get("/about", follow_redirects=False))
    assert q["prompt"] == "none"
    # Nobody is logged in there: back to the page asked for, and no second check.
    r = fresh_client.get("/sso/callback", params={"error": "login_required", "state": q["state"]},
                         follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/about"
    assert fresh_client.cookies.get(sso.CHECKED_COOKIE)
    assert fresh_client.get("/about", follow_redirects=False).status_code == 200


def test_silent_check_logs_in_someone_known_to_the_login_site(fresh_client, central):
    q = authorize_query(fresh_client.get("/", follow_redirects=False))
    central.codes["c"] = {"account_id": "acc-1", "email": "p@example.com", "session_id": "s"}
    fresh_client.get("/sso/callback", params={"code": "c", "state": q["state"]},
                     follow_redirects=False)
    r = fresh_client.get("/", follow_redirects=False)
    assert r.status_code == 200 and "Logged in as p@example.com" in r.text


@pytest.mark.parametrize("path", ["/api/daily/stats", "/impressum", "/datenschutz", "/privacy",
                                  "/contact", "/healthz", "/robots.txt"])
def test_no_silent_check_on_api_and_legal_pages(fresh_client, path):
    assert fresh_client.get(path, follow_redirects=False).status_code == 200


@pytest.mark.parametrize("headers", [
    {"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"},
    {"user-agent": "curl/8.5.0"},
    {"accept": "*/*"},
    {"sec-purpose": "prefetch"},
])
def test_no_silent_check_for_bots_and_scripts(fresh_client, headers):
    assert fresh_client.get("/", headers=headers, follow_redirects=False).status_code == 200


def test_a_browser_that_blocks_cookies_is_not_sent_round_in_circles(fresh_client):
    q = authorize_query(fresh_client.get("/", follow_redirects=False))
    fresh_client.cookies.clear()  # the state cookie never stuck
    r = fresh_client.get("/sso/callback", params={"error": "login_required", "state": q["state"]},
                         follow_redirects=False)
    fresh_client.cookies.clear()
    assert fresh_client.get(r.headers["location"], follow_redirects=False).status_code == 200


# ---- the 12-hourly session check ---------------------------------------------

def test_a_recent_login_is_not_checked(client, central):
    sso_login(client, central)
    client.get("/")
    assert central.asked == []


def test_an_ended_central_session_logs_the_device_out(client, central):
    sso_login(client, central)
    pid = player_id(client)
    _old_check(client)
    central.ended.add("sess-1")
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/"  # reloads as anonymous
    assert central.asked == ["sess-1"]
    assert auth.COOKIE_NAME not in client.cookies and player_id(client) != pid
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200 and "Logged in as" not in r.text
    assert client.get("/api/daily/stats").json()["logged_in"] is False


def test_an_ended_session_is_noticed_on_an_api_call_too(client, central):
    sso_login(client, central)
    _old_check(client)
    central.ended.add("sess-1")
    client.get("/api/daily/stats")
    assert auth.COOKIE_NAME not in client.cookies
    assert client.get("/api/daily/stats").json()["logged_in"] is False


def test_a_live_session_is_checked_once_per_12_hours(client, central):
    sso_login(client, central)
    _old_check(client)
    for _ in range(3):
        assert "Logged in as" in client.get("/").text
    assert central.asked == ["sess-1"]


def test_login_site_unreachable_keeps_the_player_logged_in(client, central):
    sso_login(client, central)
    _old_check(client)
    central.reachable = False
    for _ in range(3):
        assert "Logged in as" in client.get("/").text
    assert central.asked == ["sess-1"]  # asked again only after auth.CHECK_RETRY
    chk = auth._serializer.loads(client.cookies.get(auth.COOKIE_NAME))["chk"]
    assert abs(chk + auth.CHECK_AFTER - auth.CHECK_RETRY - time.time()) < 5


# ---- logging out ---------------------------------------------------------------

def test_logout_goes_back_to_anonymous(client, central):
    sso_login(client, central)
    finish_today(client)
    r = client.post("/api/auth/logout")
    # The page then passes through the login site, which ends its session too.
    assert r.json()["next"] == ("https://login.example.test/sso/logout?client=tetherle"
                                "&return=https%3A%2F%2Ftetherle.com%2F")
    assert client.get("/api/daily/stats").json()["logged_in"] is False
    authorize_query(client.get("/login", follow_redirects=False))
