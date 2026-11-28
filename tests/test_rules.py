"""game.py: colours, guesses, the pour. No database."""

import random

import game
import puzzle

W = ("first", "tonic")  # shares i, t; Word 2 brings o, n, c


def fresh():
    return game.new_state()


def play(state, words, *guesses):
    for g in guesses:
        assert game.guess(state, words, g) == {"ok": True}, g
    return state


def test_colours_count_repeated_letters_like_wordle():
    assert game.evaluate("crane", "crane") == ["correct"] * 5
    # One e in the answer: the first e that isn't green takes the yellow.
    assert game.evaluate("geese", "wheat") == ["absent", "absent", "correct", "absent", "absent"]
    assert game.evaluate("eerie", "there") == ["present", "absent", "present", "absent", "correct"]
    assert game.evaluate("allee", "lapel") == ["present", "present", "present", "correct", "absent"]


def test_word_1_then_word_2():
    s = play(fresh(), W, "crane")
    assert game.active_board(s, W) == 0
    play(s, W, "first")
    assert game.active_board(s, W) == 1 and game.outcome(s, W) == (False, False)
    play(s, W, "tonic")
    assert game.outcome(s, W) == (True, True)
    assert game.guess(s, W, "crane") == {"ok": False, "reason": "over"}


def test_guesses_must_be_listed_five_letter_words():
    s = fresh()
    assert game.guess(s, W, "cran") == {"ok": False, "reason": "length"}
    assert game.guess(s, W, "cr4ne") == {"ok": False, "reason": "length"}
    assert game.guess(s, W, "xqzzv") == {"ok": False, "reason": "not_word"}
    assert game.guess(s, W, " CRANE ") == {"ok": True}  # trimmed, any case
    assert s["guesses"][0] == ["crane"]


def test_six_misses_on_word_1_lose():
    s = play(fresh(), W, "crane", "sound", "pilot", "badge", "lymph")
    assert game.outcome(s, W) == (False, False)
    play(s, W, "query")
    assert game.outcome(s, W) == (True, False)


def test_five_misses_on_word_2_lose():
    s = play(fresh(), W, "first", "crane", "sound", "pilot", "badge")
    assert game.outcome(s, W) == (False, False)
    play(s, W, "lymph")
    assert game.outcome(s, W) == (True, False)


def test_the_pour_opens_after_two_word_2_rows_only():
    s = play(fresh(), W, "crane")
    assert not game.can_pour(s, W)  # still on Word 1
    play(s, W, "first", "sound")
    assert not game.can_pour(s, W)
    assert game.pour(s, W, 0) == {"ok": False, "reason": "not_ready"}
    play(s, W, "badge")
    assert game.can_pour(s, W)


def test_pour_locks_shared_letters_and_drops_the_rest():
    s = play(fresh(), W, "crane", "first", "sound", "badge")
    r = game.pour(s, W, 0)  # crane vs first: no green, all five pour
    assert r == {"ok": True, "kept": ["c", "n"], "out": ["a", "e", "r"]}
    assert s["pour"]["to"] == 2
    assert game.locked_now(s, W) == {2: "n", 4: "c"}
    assert s["pour"]["keys"] == {"c": "correct", "n": "correct", "r": "absent", "a": "absent", "e": "absent"}
    # Only once.
    assert game.pour(s, W, 0) == {"ok": False, "reason": "not_ready"}


def test_green_letters_stay_behind():
    words = ("tiger", "tonic")
    s = play(fresh(), words, "tenor", "tiger", "sound", "badge")
    assert game.pour_cols(s, words, 0) == [1, 2, 3]  # t and r are green in Word 1
    game.pour(s, words, 0)
    assert "0" not in s["pour"]["locked"]  # Word 2's t isn't handed over
    assert s["pour"]["locked"] == {"1": "o", "2": "n"}


def test_an_all_green_row_cant_pour():
    s = play(fresh(), W, "first", "sound", "badge")
    assert game.pour(s, W, 0) == {"ok": False, "reason": "all_green"}
    assert game.pour(s, W, 5) == {"ok": False, "reason": "bad_row"}
    assert s["pour"] is None


def test_a_repeated_letter_takes_one_column_each():
    words = ("geese", "eerie")
    s = play(fresh(), words, "elder", "geese", "sound", "badge")
    # elder vs geese: nothing green, all five pour; each e takes its own
    # column of eerie, and l, d have none.
    game.pour(s, words, 0)
    assert s["pour"]["locked"] == {"0": "e", "1": "e", "2": "r"}
    assert s["pour"]["keys"]["l"] == "absent"


def test_the_next_row_must_keep_the_locked_letters():
    s = play(fresh(), W, "crane", "first", "sound", "badge")
    game.pour(s, W, 0)
    assert game.guess(s, W, "toxic") == {"ok": False, "reason": "locked"}
    assert game.guess(s, W, "tunic") == {"ok": True}
    assert game.locked_now(s, W) == {}  # only the row right after the pour


def test_a_pattern_no_word_fits_lets_any_letters_through(monkeypatch):
    s = play(fresh(), W, "crane", "first", "sound", "badge")
    game.pour(s, W, 0)
    monkeypatch.setattr(game, "ALLOWED", frozenset({"crane", "first", "sound", "badge"}))
    assert game.guess(s, W, "xxnxc") == {"ok": True}


def test_view_hides_the_answers_until_the_end():
    s = play(fresh(), W, "crane")
    v = game.view(s, W)
    assert v["answers"] is None and "tonic" not in str(v) and "first" not in str(v)
    play(s, W, "first")
    assert game.view(s, W)["answers"] == ["first", None]
    assert "tonic" not in str(game.view(s, W))
    play(s, W, "tonic")
    assert game.view(s, W)["answers"] == ["first", "tonic"]


def test_every_daily_puzzle_is_a_good_pair_of_answer_words():
    answers = set(game.ANSWERS)
    assert puzzle.COUNT >= 365
    for w1, w2 in puzzle.PUZZLES.values():
        assert w1 in answers and w2 in answers and game.good_pair(w1, w2)
    assert len(set(puzzle.PUZZLES.values())) == puzzle.COUNT


def test_every_answer_is_a_valid_guess():
    assert set(game.ANSWERS) <= game.ALLOWED


def test_random_pairs_are_good_pairs():
    rng = random.Random(1)
    for _ in range(50):
        assert game.good_pair(*game.random_pair(rng))
