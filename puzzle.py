"""The daily puzzles: numbered word pairs, built offline.

tools/build_puzzles.py writes data/puzzles.json: {"epoch", "count",
"puzzles": [[w1, w2], ...]}. Puzzle n is puzzles[n - 1]. Which one a day
plays is decided in daily.puzzle_for (the admin's queue, else random); the
epoch is launch day, day No. 1. Practice games don't come from this file:
they draw a fresh random pair (game.random_pair).
"""

import json
from datetime import date
from pathlib import Path

PUZZLES_FILE = Path(__file__).parent / "data" / "puzzles.json"

_data = json.loads(PUZZLES_FILE.read_text())
EPOCH = date.fromisoformat(_data["epoch"])
PUZZLES: dict[int, tuple[str, str]] = {i + 1: (a, b) for i, (a, b) in enumerate(_data["puzzles"])}
COUNT = len(PUZZLES)
