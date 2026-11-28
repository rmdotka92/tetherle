"""Build data/puzzles.json: the numbered word pairs the daily game draws from.

    python tools/build_puzzles.py --count 730 --epoch 2026-12-01

Every pair follows game.good_pair (the two words share at least two letters
and differ in at least two). On top of that, words are spread out: no word
appears twice until every answer word has been used once (about 470
puzzles with today's 949 answers), and so on.

The file is the source of truth for puzzle numbers, and the admin's votes
(PuzzleReview) and the daily schedule refer to them. Rebuilding with another
--seed or a changed data/answers.txt renumbers every puzzle: do it only
before launch. After launch, add puzzles with --append, which keeps every
existing puzzle where it is.
"""

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import game  # noqa: E402

OUT = ROOT / "data" / "puzzles.json"


def build(count: int, seed: int, existing: list[list[str]] | None = None) -> list[list[str]]:
    rng = random.Random(seed)
    pairs = [list(p) for p in (existing or [])]
    seen_pairs = {tuple(p) for p in pairs}
    uses = Counter(w for p in pairs for w in p)
    while len(pairs) < count:
        # The least-used words first, so repeats spread out evenly.
        low = min(uses[w] for w in game.ANSWERS)
        pool = [w for w in game.ANSWERS if uses[w] == low]
        rng.shuffle(pool)
        a = pool[0]
        candidates = [b for b in pool[1:] if game.good_pair(a, b) and (a, b) not in seen_pairs]
        if not candidates:
            candidates = [b for b in game.ANSWERS
                          if game.good_pair(a, b) and (a, b) not in seen_pairs and uses[b] <= low + 1]
        if not candidates:
            uses[a] += 1  # nothing pairs with it this round: skip it once
            continue
        b = rng.choice(candidates)
        # Either order, as long as it's still a good pair (good_pair isn't
        # symmetric: it counts Word 2's letters against Word 1's).
        if rng.random() < 0.5 and game.good_pair(b, a) and (b, a) not in seen_pairs:
            a, b = b, a
        pairs.append([a, b])
        seen_pairs.add((a, b))
        uses[a] += 1
        uses[b] += 1
    return pairs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=730, help="puzzles in the file (default 730)")
    ap.add_argument("--epoch", help="launch day, puzzle day No. 1 (YYYY-MM-DD); kept from the file with --append")
    ap.add_argument("--seed", type=int, default=20261127)
    ap.add_argument("--append", action="store_true", help="keep the existing puzzles and add more after them")
    args = ap.parse_args()

    existing, epoch = None, args.epoch
    if args.append:
        old = json.loads(OUT.read_text())
        existing, epoch = old["puzzles"], old["epoch"]
        if args.count <= len(existing):
            print(f"the file already has {len(existing)} puzzles", file=sys.stderr)
            return 1
    if not epoch:
        print("--epoch is required (or use --append)", file=sys.stderr)
        return 1
    pairs = build(args.count, args.seed + len(existing or []), existing)
    OUT.write_text(json.dumps({"epoch": epoch, "count": len(pairs), "puzzles": pairs}, indent=0) + "\n")
    print(f"wrote {len(pairs)} puzzles to {OUT.relative_to(ROOT)} (epoch {epoch})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
