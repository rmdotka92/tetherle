"""The Tetherle rules: no database, no requests.

A game is two five-letter words played one after the other, Wordle-style:
Word 1 in up to six guesses, then Word 2 in up to five. Once per game, from
Word 2's third row on, the player may *tether* (loan) one of their Word 1 rows
to Word 2 (called "pour" in the code, the API and the stored state): that
row's non-green letters ride across; the ones that are in Word 2 lock in
green at their place in the next row, the rest are shown as not in Word 2.
The green ones stay behind (they belong to Word 1).

The state of a game is a plain dict (stored as JSON by daily.py):

    {"guesses": [[...Word 1 guesses], [...Word 2 guesses]],
     "pour": None or {"from": row in Word 1, "to": row in Word 2,
                      "locked": {"<col>": letter, ...},
                      "keys": {letter: "correct" | "absent", ...}}}

`words` is the (w1, w2) pair. Everything here is deterministic, so the same
state always gives the same view, and the client never needs the answers.
"""

from pathlib import Path

DATA = Path(__file__).parent / "data"
ANSWERS = [w for w in (DATA / "answers.txt").read_text().split() if w]
ALLOWED = frozenset(w for w in (DATA / "allowed.txt").read_text().split() if w)

LENGTH = 5
MAX_ROWS = (6, 5)
# Word 2 rows that must be played before the pour unlocks (it is used on
# the third row or later).
POUR_AFTER_ROWS = 2


def new_state() -> dict:
    return {"guesses": [[], []], "pour": None}


def evaluate(guess: str, answer: str) -> list[str]:
    """Wordle colours for `guess`: "correct", "present" or "absent" per
    letter, with repeated letters counted the usual way (greens first, then
    yellows while the answer has copies left)."""
    res = ["absent"] * LENGTH
    left: dict[str, int] = {}
    for i in range(LENGTH):
        if guess[i] == answer[i]:
            res[i] = "correct"
        else:
            left[answer[i]] = left.get(answer[i], 0) + 1
    for i in range(LENGTH):
        if res[i] != "correct" and left.get(guess[i], 0) > 0:
            res[i] = "present"
            left[guess[i]] -= 1
    return res


def results(state: dict, words: tuple[str, str]) -> list[list[list[str]]]:
    return [[evaluate(g, words[b]) for g in state["guesses"][b]] for b in (0, 1)]


def solved(state: dict, words: tuple[str, str], board: int) -> bool:
    g = state["guesses"][board]
    return bool(g) and g[-1] == words[board]


def active_board(state: dict, words: tuple[str, str]) -> int:
    return 1 if solved(state, words, 0) else 0


def outcome(state: dict, words: tuple[str, str]) -> tuple[bool, bool]:
    """(over, won)."""
    if solved(state, words, 1):
        return True, True
    b = active_board(state, words)
    if len(state["guesses"][b]) >= MAX_ROWS[b]:
        return True, False
    return False, False


def pour_cols(state: dict, words: tuple[str, str], row: int) -> list[int]:
    """The columns of Word 1 row `row` that would pour: its non-green ones."""
    res = evaluate(state["guesses"][0][row], words[0])
    return [i for i in range(LENGTH) if res[i] != "correct"]


def can_pour(state: dict, words: tuple[str, str]) -> bool:
    over, _ = outcome(state, words)
    return (not over and state["pour"] is None and active_board(state, words) == 1
            and len(state["guesses"][1]) >= POUR_AFTER_ROWS)


def locked_now(state: dict, words: tuple[str, str]) -> dict[int, str]:
    """{col: letter} the row being typed must keep: the poured letters, on the
    row right after the pour; nothing otherwise."""
    p = state["pour"]
    if p and active_board(state, words) == 1 and len(state["guesses"][1]) == p["to"]:
        return {int(c): letter for c, letter in p["locked"].items()}
    return {}


def _fits_any(locked: dict[int, str]) -> bool:
    return any(all(w[c] == letter for c, letter in locked.items()) for w in ALLOWED)


def guess(state: dict, words: tuple[str, str], word: str) -> dict:
    """Play `word` on the active board. Returns {"ok": True} (and changes
    `state`), or {"ok": False, "reason"} with `state` untouched. Reasons:
    over, length, not_word, locked (doesn't keep the poured letters)."""
    word = (word or "").strip().lower()
    if outcome(state, words)[0]:
        return {"ok": False, "reason": "over"}
    if len(word) != LENGTH or not word.isascii() or not word.isalpha():
        return {"ok": False, "reason": "length"}
    locked = locked_now(state, words)
    if any(word[c] != letter for c, letter in locked.items()):
        return {"ok": False, "reason": "locked"}
    if word not in ALLOWED and not (locked and not _fits_any(locked)):
        # After a pour, a pattern no listed word fits would leave the player
        # stuck, so then any letters around the locked ones count.
        return {"ok": False, "reason": "not_word"}
    state["guesses"][active_board(state, words)].append(word)
    return {"ok": True}


def pour(state: dict, words: tuple[str, str], row: int) -> dict:
    """Pour Word 1 row `row` into Word 2's next row. Returns {"ok": True,
    "kept": [letters locked in], "out": [letters not in Word 2]} or
    {"ok": False, "reason"}: not_ready, bad_row, all_green.

    Each poured letter takes the first free column of Word 2 holding that
    letter, left to right in the order the letters sit in the row; a letter
    with no free column left falls away."""
    if not can_pour(state, words):
        return {"ok": False, "reason": "not_ready"}
    if not isinstance(row, int) or not 0 <= row < len(state["guesses"][0]):
        return {"ok": False, "reason": "bad_row"}
    cols = pour_cols(state, words, row)
    if not cols:
        return {"ok": False, "reason": "all_green"}
    src, w2 = state["guesses"][0][row], words[1]
    used = [False] * LENGTH
    locked, keys = {}, {}
    for i in cols:
        letter = src[i]
        j = next((k for k in range(LENGTH) if not used[k] and w2[k] == letter), -1)
        if j >= 0:
            used[j] = True
            locked[str(j)] = letter
            keys[letter] = "correct"
    for i in cols:
        keys.setdefault(src[i], "absent")
    state["pour"] = {"from": row, "to": len(state["guesses"][1]), "locked": locked, "keys": keys}
    return {
        "ok": True,
        "kept": sorted({v for v in locked.values()}),
        "out": sorted(k for k, v in keys.items() if v == "absent"),
    }


def view(state: dict, words: tuple[str, str]) -> dict:
    """What the page draws: guesses with their colours, the pour, which
    board is live and what the row being typed must keep. The answers only
    once the game is over."""
    over, won = outcome(state, words)
    p = state["pour"]
    out = {
        "guesses": state["guesses"],
        "results": results(state, words),
        "active": active_board(state, words),
        "max_rows": list(MAX_ROWS),
        "pour_after": POUR_AFTER_ROWS,
        "pour": None,
        "can_pour": can_pour(state, words),
        # Columns of each Word 1 row that would pour (empty = all green).
        "pour_cols": [pour_cols(state, words, r) for r in range(len(state["guesses"][0]))],
        "locked": {str(c): letter for c, letter in locked_now(state, words).items()},
        "over": over,
        "won": won,
        "answers": list(words) if over else None,
    }
    if p:
        out["pour"] = {
            "from": p["from"], "to": p["to"], "locked": p["locked"], "keys": p["keys"],
            # Columns of the Word 1 row that poured (for the animation).
            "src_cols": pour_cols(state, words, p["from"]),
        }
    # Word 1 is no secret once it's solved: the share text and result say it.
    if not over and solved(state, words, 0):
        out["answers"] = [words[0], None]
    return out


def total_guesses(state: dict) -> int:
    return len(state["guesses"][0]) + len(state["guesses"][1])


# --- picking pairs ------------------------------------------------------------ #

def new_letters(w2: str, w1: str) -> int:
    return len({c for c in w2 if c not in w1})


def shared_letters(w2: str, w1: str) -> int:
    return len({c for c in w2 if c in w1})


def good_pair(w1: str, w2: str) -> bool:
    """A pair worth playing (as in Cascadle): different words that share at
    least two letters (so a pour can carry something) and differ in at least
    two (so it can't carry everything)."""
    return w1 != w2 and new_letters(w2, w1) >= 2 and shared_letters(w2, w1) >= 2


def random_pair(rng) -> tuple[str, str]:
    while True:
        a, b = rng.choice(ANSWERS), rng.choice(ANSWERS)
        if good_pair(a, b):
            return a, b
