"""The admin puzzle review and how it feeds the daily schedule."""

from datetime import timedelta

from sqlmodel import Session, select

import daily
import puzzle
from conftest import NOW, guess, win
from database import engine
from models import DailySchedule, PuzzleReview

TOKEN = "test-admin-token"  # matches tests/conftest.py
AUTH = {"X-Admin-Token": TOKEN}


def vote(client, n, verdict):
    r = client.post("/api/admin/review", json={"n": n, "verdict": verdict}, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


def tomorrow(monkeypatch):
    monkeypatch.setattr(daily, "_now_utc", lambda: NOW + timedelta(days=1))


def test_admin_needs_the_token(client):
    assert client.get("/admin").status_code == 401  # the login form
    assert client.get("/admin", headers={"X-Admin-Token": "nope"}).status_code == 401
    assert client.get("/admin", headers=AUTH).status_code == 200
    assert client.post("/api/admin/review", json={"n": 1, "verdict": "up"}).status_code == 403


def test_token_in_the_url_is_not_accepted(client):
    assert client.get("/admin", params={"token": TOKEN}).status_code == 401


def test_admin_is_off_without_a_token(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN")
    assert client.get("/admin", headers=AUTH).status_code == 404
    assert client.post("/admin/login", data={"token": TOKEN}).status_code == 404


def test_login_sets_the_cookie(client):
    r = client.post("/admin/login", data={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert client.get("/admin").status_code == 200
    r = client.post("/admin/login", data={"token": f" {TOKEN} "}, follow_redirects=False)
    assert r.headers["location"] == "/admin"
    r = client.post("/admin/login", data={"token": "wrong"}, follow_redirects=False)
    assert r.headers["location"] == "/admin?error=1"


def test_review_page_shows_the_puzzle_and_its_answer(client):
    html = client.get("/admin", params={"n": 7}, headers=AUTH).text
    w1, w2 = puzzle.PUZZLES[7]
    assert "Review #7" in html and f"{w1.upper()} → {w2.upper()}" in html
    assert 'name="robots" content="noindex"' in html


def test_voting_moves_on_to_an_unreviewed_puzzle(client):
    seen = {5}
    j = vote(client, 5, "up")
    for _ in range(10):
        assert j["next"] not in seen
        seen.add(j["next"])
        j = vote(client, j["next"], "down")


def test_the_next_day_plays_the_oldest_upvote(client, monkeypatch):
    client.get("/api/daily")  # today gets its (random) puzzle first
    vote(client, 12, "up")
    vote(client, 30, "up")
    tomorrow(monkeypatch)
    assert client.get("/api/daily").json()["n"] == 12
    with Session(engine) as s:
        row = s.get(DailySchedule, daily.current_puzzle_date())
        assert (row.puzzle_number, row.source) == (12, "queue")
        assert [r.puzzle_number for r in daily.queue(s)] == [30]


def test_a_day_keeps_its_puzzle(client):
    n = client.get("/api/daily").json()["n"]
    vote(client, n % puzzle.COUNT + 1, "up")  # a queued puzzle doesn't replace today's
    assert client.get("/api/daily").json()["n"] == n


def test_random_picks_skip_downvoted_puzzles(client):
    keep = 42
    with Session(engine) as s:
        for n, p in puzzle.PUZZLES.items():
            if n != keep:
                s.add(PuzzleReview(puzzle_number=n, verdict="down", w1=p[0], w2=p[1]))
        s.commit()
    assert client.get("/api/daily").json()["n"] == keep


def test_a_review_of_a_rebuilt_puzzle_is_ignored(client):
    with Session(engine) as s:
        s.add(PuzzleReview(puzzle_number=9, verdict="up", w1="old", w2="words"))
        s.commit()
        assert daily.queue(s) == []


def test_unqueue_removes_the_vote(client):
    vote(client, 3, "up")
    assert client.post("/api/admin/unqueue", json={"n": 3}, headers=AUTH).status_code == 200
    with Session(engine) as s:
        assert s.exec(select(PuzzleReview)).all() == []


def test_admin_plays_any_puzzle(client):
    assert client.get("/api/daily", params={"n": 8}, headers=AUTH).json()["n"] == 8
    assert client.get("/api/daily", params={"n": 8}).json()["mode"] == "daily"  # a player gets today's


def test_review_play_does_not_count_in_stats(client, log_in):
    log_in(client)
    client.headers.update(AUTH)
    win(client, puzzle.PUZZLES[8], n=8)
    assert client.get("/api/daily", params={"n": 8}).json()["won"]
    assert client.get("/api/daily/stats").json()["played"] == 0


def test_the_queue_can_be_reordered(client, monkeypatch):
    client.get("/api/daily")  # today is picked; the queue starts tomorrow
    for n in (12, 30, 45):
        vote(client, n, "up")
    r = client.post("/api/admin/queue-order", json={"order": [45, 12, 30]}, headers=AUTH)
    assert r.status_code == 200
    vote(client, 7, "up")  # a new upvote joins the end
    with Session(engine) as s:
        assert [q.puzzle_number for q in daily.queue(s)] == [45, 12, 30, 7]
    tomorrow(monkeypatch)
    assert client.get("/api/daily").json()["n"] == 45


def test_reordering_needs_the_whole_current_queue(client):
    vote(client, 12, "up")
    vote(client, 30, "up")
    for order in ([12], [30, 12, 99], [30, 30]):
        r = client.post("/api/admin/queue-order", json={"order": order}, headers=AUTH)
        assert r.status_code == 409
    assert client.post("/api/admin/queue-order", json={"order": [30, 12]}).status_code == 403


def test_the_queue_shows_when_each_puzzle_plays(client):
    client.get("/api/daily")
    vote(client, 12, "up")
    vote(client, 30, "up")
    html = client.get("/admin", params={"n": 1}, headers=AUTH).text
    first = daily.current_puzzle_date() + timedelta(days=1)
    for i, n in enumerate((12, 30)):
        day = first + timedelta(days=i)
        d = day.strftime('%a %-d %b')
        assert f'data-n="{n}" data-plays="{d}"' in html


def _todays_n(client) -> int:
    return client.get("/api/daily").json()["n"]


def test_replace_today_plays_the_next_queued_puzzle_and_resets_games(client, today_puzzle):
    old = _todays_n(client)
    vote(client, old, "up")  # as if today came from the queue
    assert guess(client, "crane" if "crane" not in today_puzzle else "sound")["result"]["ok"]
    nxt = next(n for n in puzzle.PUZZLES if n != old)
    vote(client, nxt, "up")
    r = client.post("/api/admin/replace-today", headers=AUTH)
    assert r.status_code == 200 and r.json()["n"] == nxt
    state = client.get("/api/daily").json()
    assert state["n"] == nxt and state["guesses"] == [[], []]
    with Session(engine) as s:
        assert daily.queue(s) == []  # the new one is played, the old one doesn't requeue
        assert s.get(DailySchedule, daily.current_puzzle_date()).puzzle_number == nxt


def test_replace_today_needs_a_queue_and_the_token(client, today_puzzle):
    assert client.post("/api/admin/replace-today").status_code in (403, 404)
    assert client.post("/api/admin/replace-today", headers=AUTH).status_code == 409


def test_a_game_on_a_replaced_puzzle_is_reset(client, today_puzzle):
    # Another worker's stale cache can start a game on the old puzzle.
    old = _todays_n(client)
    guess(client, "crane" if "crane" not in today_puzzle else "sound")
    nxt = next(n for n in puzzle.PUZZLES if n != old)
    with Session(engine) as s:
        row = s.get(DailySchedule, daily.current_puzzle_date())
        row.puzzle_number, (row.w1, row.w2) = nxt, puzzle.PUZZLES[nxt]
        s.add(row)
        s.commit()
    daily.clear_puzzle_cache()
    state = client.get("/api/daily").json()
    assert state["n"] == nxt and state["guesses"] == [[], []]
