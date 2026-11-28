"""Download your data, and deleting an account when the login site says so
(accounts.py, /api/account/export, /internal/account-deleted)."""

import json
import time

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

import accounts
import daily
import sso
from conftest import win
from database import engine
from models import AppUser, DeletedAccount, PuzzleProgress


def _linked(log_in, client) -> str:
    """A logged-in account, linked to its dharamgames account acc-<pid>."""
    pid = log_in(client)
    with Session(engine) as s:
        s.get(AppUser, f"test-account-{pid}").account_id = f"acc-{pid}"
        s.commit()
    return pid


def _deleted_call(client, account_id, timestamp=None, signature=None):
    """The login site's call, signed as its deletions.py signs it."""
    body = json.dumps({"account_id": account_id}, separators=(",", ":")).encode()
    timestamp = str(int(time.time())) if timestamp is None else timestamp
    return client.post("/internal/account-deleted", content=body, headers={
        "Content-Type": "application/json",
        "X-DG-Timestamp": timestamp,
        "X-DG-Signature": sso.sign(timestamp, body) if signature is None else signature,
    })


def test_export_needs_an_account(client):
    assert client.get("/api/account/export").status_code == 401


def test_export_contains_the_players_games(client, today_puzzle, log_in):
    log_in(client)
    win(client, today_puzzle)
    r = client.get("/api/account/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["site"] == "tetherle.com"
    game = data["daily_puzzles"][0]
    assert game["guesses"] == [[today_puzzle[0]], [today_puzzle[1]]] and game["won"] is True


def test_the_login_sites_call_deletes_everything(client, today_puzzle, log_in):
    pid = _linked(log_in, client)
    win(client, today_puzzle)
    r = _deleted_call(client, f"acc-{pid}")
    assert r.status_code == 200 and r.json()["found"] is True
    assert "set-cookie" not in r.headers  # the login site isn't a player
    with Session(engine) as s:
        assert s.exec(select(AppUser)).all() == []
        assert s.exec(select(PuzzleProgress)).all() == []
        assert s.get(DeletedAccount, f"test-account-{pid}").player_id == pid
    assert client.get("/api/daily/stats").json()["logged_in"] is False


def test_the_call_can_be_repeated_and_made_for_an_unknown_account(client, log_in):
    pid = _linked(log_in, client)
    assert _deleted_call(client, f"acc-{pid}").status_code == 200
    again = _deleted_call(client, f"acc-{pid}")
    assert again.status_code == 200 and again.json()["found"] is False
    assert _deleted_call(client, "never-played-here").status_code == 200


def test_a_call_with_a_wrong_or_old_signature_deletes_nothing(client, log_in):
    account_id = f"acc-{_linked(log_in, client)}"
    old = str(int(time.time()) - sso.WEBHOOK_MAX_AGE - 60)
    assert _deleted_call(client, account_id, signature="0" * 64).status_code == 401
    assert _deleted_call(client, account_id, signature="not-hex").status_code == 401
    assert _deleted_call(client, account_id, timestamp=old).status_code == 401
    assert _deleted_call(client, account_id, timestamp="soon").status_code == 401
    assert client.post("/internal/account-deleted",
                       json={"account_id": account_id}).status_code == 401
    with Session(engine) as s:
        assert len(s.exec(select(AppUser)).all()) == 1


def test_a_database_failure_answers_500_so_the_login_site_calls_again(client, log_in,
                                                                      monkeypatch):
    pid = _linked(log_in, client)
    real = accounts._delete_rows

    def broken(session, player_id):
        raise OperationalError("DELETE", {}, Exception("connection lost"))

    monkeypatch.setattr(accounts, "_delete_rows", broken)
    assert _deleted_call(client, f"acc-{pid}").status_code == 500
    with Session(engine) as s:
        assert len(s.exec(select(AppUser)).all()) == 1
    monkeypatch.setattr(accounts, "_delete_rows", real)
    assert _deleted_call(client, f"acc-{pid}").status_code == 200


def test_the_old_delete_route_is_gone(client, log_in):
    log_in(client)
    assert client.post("/api/account/delete", json={"confirm": "DELETE"}).status_code in (404, 405)


def test_reapply_deletions_after_restoring_an_old_backup(client, today_puzzle, log_in):
    pid = _linked(log_in, client)
    _deleted_call(client, f"acc-{pid}")
    with Session(engine) as s:  # "restore" the old rows
        s.add(AppUser(id=f"test-account-{pid}", email="x@example.com", canonical_player_id=pid))
        s.add(PuzzleProgress(player_id=pid, puzzle_date=daily.current_puzzle_date(),
                             puzzle_number=1, w1=today_puzzle[0], w2=today_puzzle[1]))
        s.commit()
        assert accounts.reapply_deletions(s) == 1
        assert s.exec(select(AppUser)).all() == []
        assert s.exec(select(PuzzleProgress)).all() == []


def test_login_page_links_to_the_dharamgames_account_page(client, log_in):
    _linked(log_in, client)
    import auth
    from conftest import COOKIE_DOMAIN
    client.cookies.set(auth.COOKIE_NAME, auth._serializer.dumps(
        {"user_id": f"test-account-{_pid(client)}", "email": "x@example.com", "sid": "sess-1",
         "chk": int(time.time()), "iat": int(time.time())}), domain=COOKIE_DOMAIN)
    html = client.get("/login").text
    assert "Download my data" in html and "Go to your dharamgames account" in html
    assert "delete-form" not in html


def _pid(client) -> str:
    from conftest import player_id
    return player_id(client)
