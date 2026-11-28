"""The play page and the game API (app.py, daily.py)."""

import json
from datetime import timedelta

from sqlmodel import Session, select

import daily
import puzzle
from conftest import NOW, a_miss_word, guess, lose, player_id, pour, win
from database import engine
from models import DailySchedule, PuzzleProgress


def page_state(html: str) -> dict:
    start = html.index('<script id="state" type="application/json">') + len('<script id="state" type="application/json">')
    return json.loads(html[start:html.index("</script>", start)])


def test_the_page_carries_the_state_but_not_the_answers(client, today_puzzle):
    html = client.get("/").text
    state = page_state(html)
    assert state["mode"] == "daily" and state["number"] == 1 and state["date"] == daily.current_puzzle_date().isoformat()
    assert state["guesses"] == [[], []] and state["answers"] is None
    w1, w2 = today_puzzle
    assert f'"{w1}"' not in html and f'"{w2}"' not in html


def test_a_guess_comes_back_with_its_colours(client, today_puzzle):
    miss = a_miss_word(today_puzzle)
    j = guess(client, miss)
    assert j["result"]["ok"] is True
    assert j["state"]["guesses"][0] == [miss] and len(j["state"]["results"][0][0]) == 5
    assert j["state"]["started"] is True


def test_a_word_not_in_the_list_costs_nothing(client):
    j = guess(client, "qxzvw")
    assert j["result"] == {"ok": False, "reason": "not_word"}
    assert j["state"]["guesses"] == [[], []]


def test_solving_word_1_reveals_only_word_1(client, today_puzzle):
    w1, w2 = today_puzzle
    j = guess(client, w1)
    assert j["state"]["active"] == 1 and j["state"]["answers"] == [w1, None]
    assert w2 not in json.dumps(j["state"])


def test_a_win_ends_the_day_and_reveals_both(client, today_puzzle):
    j = win(client, today_puzzle)
    assert j["result"]["first_finish"] is True
    s = j["state"]
    assert s["over"] and s["won"] and s["answers"] == list(today_puzzle)
    assert guess(client, "crane")["result"] == {"ok": False, "reason": "over"}
    # A reload shows the finished game.
    assert page_state(client.get("/").text)["won"] is True


def test_six_misses_lose(client, today_puzzle):
    j = lose(client, today_puzzle)
    assert j["state"]["over"] and not j["state"]["won"]
    assert j["state"]["answers"] == list(today_puzzle)


def test_the_pour_through_the_api(client, today_puzzle):
    w1, w2 = today_puzzle
    miss = [w for w in ("crane", "pilot", "sound", "badge") if w not in today_puzzle]
    guess(client, miss[0])
    guess(client, w1)
    assert pour(client, 0)["result"] == {"ok": False, "reason": "not_ready"}
    guess(client, miss[1])
    j = guess(client, miss[2])
    assert j["state"]["can_pour"] is True
    j = pour(client, 0)
    assert j["result"]["ok"] is True
    s = j["state"]
    assert s["pour"]["from"] == 0 and s["pour"]["to"] == 2
    # Every locked letter is right, and is Word 2's.
    assert all(w2[int(c)] == letter for c, letter in s["locked"].items())
    assert s["locked"] == s["pour"]["locked"]
    assert pour(client, 1)["result"]["reason"] == "not_ready"  # once per game
    # Solving now keeps the locked letters, so it's accepted.
    j = guess(client, w2)
    assert j["state"]["won"] and j["state"]["pour"]["to"] == 2


def test_progress_is_per_player(client, today_puzzle):
    guess(client, a_miss_word(today_puzzle))
    client.cookies.clear()
    assert client.get("/api/daily").json()["guesses"] == [[], []]


def test_everyone_gets_the_same_pair_all_day(client, today_puzzle):
    with Session(engine) as s:
        assert s.exec(select(DailySchedule)).one().w1 == today_puzzle[0]
    win(client, today_puzzle)
    client.cookies.clear()
    assert win(client, today_puzzle)["state"]["won"]


def test_a_finished_day_cant_be_played_by_naming_it(client, today_puzzle):
    yesterday = (daily.current_puzzle_date() - timedelta(days=1)).isoformat()
    r = client.post("/api/daily/guess", json={"word": "crane"}, params={"day": yesterday})
    assert r.status_code == 410


def test_grace_period_keeps_yesterdays_game(client, today_puzzle, monkeypatch):
    guess(client, a_miss_word(today_puzzle))
    day = daily.current_puzzle_date()
    # Ten minutes after the next reset.
    later = daily.next_reset_at(NOW) + timedelta(minutes=10)
    monkeypatch.setattr(daily, "_now_utc", lambda: later)
    s = client.get("/api/daily").json()
    assert s["date"] == day.isoformat() and len(s["guesses"][0]) == 1
    j = win(client, today_puzzle, day=day.isoformat())
    assert j["state"]["won"] and j["state"]["new_puzzle_ready"] is True
    # Done: the page now shows today's puzzle.
    assert client.get("/api/daily").json()["date"] == (day + timedelta(days=1)).isoformat()


def test_practice_is_separate_and_renewable(client, today_puzzle):
    s = client.get("/api/daily", params={"practice": 1}).json()
    assert s["mode"] == "practice" and s["date"] is None and s["answers"] is None
    with Session(engine) as session:
        row = session.exec(select(PuzzleProgress).where(PuzzleProgress.puzzle_date == daily.PRACTICE_KEY)).one()
        words = (row.w1, row.w2)
    # The same pair on a reload, until a new one is asked for.
    assert win(client, words, practice=1)["state"]["won"]
    assert client.get("/api/daily").json()["guesses"] == [[], []]  # the daily is untouched
    fresh = client.post("/api/practice/new").json()
    assert fresh["mode"] == "practice" and fresh["guesses"] == [[], []] and not fresh["over"]
    html = client.get("/practice").text
    assert page_state(html)["mode"] == "practice" and 'id="new-practice"' in html


def test_practice_and_review_dont_count_in_stats(client, today_puzzle, log_in):
    log_in(client)
    client.get("/api/daily", params={"practice": 1})
    with Session(engine) as session:
        row = session.exec(select(PuzzleProgress)).one()
        words = (row.w1, row.w2)
    win(client, words, practice=1)
    assert client.get("/api/daily/stats").json()["played"] == 0
    win(client, today_puzzle)
    st = client.get("/api/daily/stats").json()
    assert st["played"] == 1 and st["solved"] == 1 and st["current_streak"] == 1


def test_puzzle_n_only_for_the_admin(client, today_puzzle):
    other = next(n for n, p in puzzle.PUZZLES.items() if p != today_puzzle)
    assert client.get("/api/daily", params={"n": other}).json()["mode"] == "daily"
    client.cookies.set("admin_token", "test-admin-token", domain="testserver.local")
    s = client.get("/api/daily", params={"n": other}).json()
    assert s["mode"] == "review" and s["n"] == other
    j = win(client, puzzle.PUZZLES[other], n=other)
    assert j["state"]["won"] and j["state"]["mode"] == "review"


def test_comparison_needs_enough_other_finishers(client, today_puzzle):
    d = daily.current_puzzle_date()
    with Session(engine) as s:
        for i in range(daily.MIN_OTHERS_TO_COMPARE):
            s.add(PuzzleProgress(player_id=f"other-{i}", puzzle_date=d, puzzle_number=1,
                                 w1=today_puzzle[0], w2=today_puzzle[1], over=True, won=True,
                                 guesses_json=json.dumps([["crane", "sound", today_puzzle[0]], [today_puzzle[1]]])))
        s.commit()
    assert "better_than_pct" not in client.get("/api/daily/stats").json()
    win(client, today_puzzle)  # 2 guesses beats everyone's 4
    st = client.get("/api/daily/stats", params={"day": d.isoformat()}).json()
    assert st["better_than_pct"] == 100


def test_the_first_guess_creates_the_row(client, today_puzzle):
    client.get("/")
    with Session(engine) as s:
        assert s.exec(select(PuzzleProgress)).all() == []
    guess(client, a_miss_word(today_puzzle))
    with Session(engine) as s:
        row = s.exec(select(PuzzleProgress)).one()
        assert row.player_id == player_id(client) and (row.w1, row.w2) == today_puzzle
