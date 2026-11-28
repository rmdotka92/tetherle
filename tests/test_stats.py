from datetime import timedelta

from sqlmodel import Session, delete, select

import daily
import retention
import stats
from conftest import NOW, a_miss_word, guess, lose, pour, win
from database import engine
from models import DailyPuzzleStats, DailyStats, PuzzleProgress
from test_admin import AUTH


def test_stats_page_needs_the_token(client):
    assert client.get("/admin/stats").status_code == 401
    assert client.get("/admin/stats", headers=AUTH).status_code == 200


def test_today_is_counted_live(client, today_puzzle):
    win(client, today_puzzle, extra=1)
    client.cookies.clear()
    lose(client, today_puzzle)
    with Session(engine) as s:
        w = stats.stats_window(s, 7)
    day, puz = w["days"][0], w["puzzles"][0]
    assert day["live"] and day["players"] == 2 and day["new_players"] == 2
    assert (puz["won"], puz["lost_w1"], puz["lost_w2"]) == (1, 1, 0)
    assert puz["guesses_dist"][1] == 1  # 3 guesses in all
    assert (puz["won_w1_guesses"], puz["won_w2_guesses"]) == (2, 1)
    html = client.get("/admin/stats", headers=AUTH).text
    assert f"{today_puzzle[0].upper()} → {today_puzzle[1].upper()}" in html and "50%" in html
    with Session(engine) as s:
        assert s.get(DailyStats, daily.current_puzzle_date()) is None  # today is never stored


def test_a_finished_day_is_frozen_and_survives_its_rows(client, today_puzzle, monkeypatch):
    guess(client, a_miss_word(today_puzzle))
    monkeypatch.setattr(daily, "_now_utc", lambda: NOW + timedelta(days=1))
    with Session(engine) as s:
        stats.stats_window(s, 7)
        s.exec(delete(PuzzleProgress))
        s.commit()
        puz = stats.stats_window(s, 7)["puzzles"][1]
    assert puz["players"] == 1 and puz["unfinished"] == 1 and not puz["live"]


def test_retention_freezes_the_days_it_deletes(client, today_puzzle):
    win(client, today_puzzle)
    with Session(engine) as s:
        retention.run(s, today=daily.current_puzzle_date() + timedelta(days=40))
        assert s.exec(select(PuzzleProgress)).all() == []
        assert s.exec(select(DailyPuzzleStats)).one().won == 1


def test_review_play_is_not_a_daily_player(client):
    client.headers.update(AUTH)
    win(client, daily.puzzle.PUZZLES[8], n=8)
    with Session(engine) as s:
        assert stats.stats_window(s, 7)["days"][0]["players"] == 0


def test_yesterday_is_not_frozen_during_the_grace_period(client, today_puzzle, monkeypatch):
    guess(client, today_puzzle[0])
    reset = daily.next_reset_at(NOW)
    monkeypatch.setattr(daily, "_now_utc", lambda: reset + timedelta(minutes=30))
    with Session(engine) as s:
        assert stats.stats_window(s, 7)["puzzles"][1]["unfinished"] == 1
        assert s.get(DailyStats, NOW.date()) is None

    guess(client, today_puzzle[1], day=NOW.date().isoformat())
    with Session(engine) as s:
        puz = stats.stats_window(s, 7)["puzzles"][1]
        assert puz["won"] == 1 and not puz["live"]

    monkeypatch.setattr(daily, "_now_utc", lambda: reset + daily.RESET_GRACE)
    with Session(engine) as s:
        assert stats.stats_window(s, 7)["puzzles"][1]["won"] == 1


def test_the_pour_is_counted(client, today_puzzle):
    miss = [w for w in ("crane", "pilot", "sound") if w not in today_puzzle]
    guess(client, miss[0])
    guess(client, today_puzzle[0])
    guess(client, miss[1])
    guess(client, miss[2])
    assert pour(client, 0)["result"]["ok"]
    with Session(engine) as s:
        assert stats.stats_window(s, 7)["puzzles"][0]["poured"] == 1
