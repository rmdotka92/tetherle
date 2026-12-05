"""Pages, health check, crawler files, rate limits, retention."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

import app as app_module
import daily
import ratelimit
import retention
from conftest import guess, sso_login, win
from database import engine
from models import AppUser, PuzzleProgress


@pytest.mark.parametrize("path", ["/", "/practice", "/about", "/contact", "/impressum", "/datenschutz", "/privacy", "/login"])
def test_pages_render_without_third_party_requests(client, central, path):
    if path == "/login":  # the account page; logged out, /login redirects to the login site
        sso_login(client, central)
    r = client.get(path)
    assert r.status_code == 200
    assert "fonts.googleapis" not in r.text and "fonts.gstatic" not in r.text
    assert "whichcity" not in r.text.lower() and "which city" not in r.text.lower()


@pytest.mark.parametrize("path", ["/", "/about", "/login"])
def test_how_to_play_is_in_the_top_bar_everywhere(client, central, path):
    if path == "/login":
        sso_login(client, central)
    html = client.get(path).text
    assert 'title="How to Play?"' in html and '<dialog id="help"' in html
    assert "Only non-green letters of tethered row" in html  # the dialog is on every page


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok", "db": "ok"}
    assert "pid=" not in r.headers.get("set-cookie", "")


def test_healthz_reports_db_down(client, monkeypatch):
    def broken_connect(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    # Scoped, so the fresh_db fixture can still drop the tables afterwards.
    with monkeypatch.context() as m:
        m.setattr(app_module.engine, "connect", broken_connect)
        r = client.get("/healthz")
    assert r.status_code == 503 and "refused" not in r.text


def test_robots_and_sitemap(client):
    robots = client.get("/robots.txt").text
    assert "Disallow: /api/" in robots and "Disallow: /practice" in robots
    assert "https://tetherle.com/about" in client.get("/sitemap.xml").text


def test_analytics_only_when_configured(client, monkeypatch):
    assert "data-website-id" not in client.get("/").text
    monkeypatch.setitem(app_module.ANALYTICS, "website_id", "abc-123")
    html = client.get("/").text
    assert 'data-website-id="abc-123"' in html and 'data-domains="tetherle.com,www.tetherle.com"' in html


def test_guesses_are_rate_limited_per_player(client, today_puzzle):
    for _ in range(ratelimit.DAILY_PLAYER.limit):
        client.post("/api/daily/guess", json={"word": "zzzzz"})
    r = client.post("/api/daily/guess", json={"word": "crane"})
    assert r.status_code == 429 and r.json()["ok"] is False


def test_contact_without_resend_says_so(client):
    r = client.post("/api/contact", json={"email": "a@b.co", "message": "hi"})
    assert r.status_code == 503 and "contact@" in r.json()["reason"]


def test_contact_trap_field_pretends_success(client):
    assert client.post("/api/contact", json={"website": "spam"}).json() == {"ok": True}


def test_retention_deletes_old_anonymous_games_only(client, today_puzzle, log_in):
    win(client, today_puzzle)
    client.cookies.clear()
    log_in(client)
    win(client, today_puzzle)
    later = daily.current_puzzle_date() + timedelta(days=retention.RETENTION_DAYS + 1)
    with Session(engine) as s:
        assert retention.run(s, today=later, dry_run=True) == {"progress_rows": 1}
        assert retention.run(s, today=later) == {"progress_rows": 1}
        left = s.exec(select(PuzzleProgress.player_id)).all()
        assert left == [s.exec(select(AppUser.canonical_player_id)).one()]


def test_retention_keeps_recent_practice_and_drops_idle_ones(client, monkeypatch):
    guess(client, "crane", practice=1)
    with Session(engine) as s:
        assert retention.run(s, dry_run=True) == {"progress_rows": 0}
        row = s.exec(select(PuzzleProgress)).one()
        row.updated_at = datetime.now(timezone.utc) - timedelta(days=retention.RETENTION_DAYS + 1)
        s.add(row)
        s.commit()
        assert retention.run(s) == {"progress_rows": 1}
