# Tetherle

A daily word game at [tetherle.com](https://tetherle.com): two Wordle boards and one loan. Solve Word 1 (6 tries),
then Word 2 (5 tries). Once per game, from Word 2's third row, tether one of your Word 1 rows to Word 2 ("pour" in the code and API): its
non-green letters fall down, the ones Word 2 has lock in green where they belong, the rest are shown as not in it.

Started as the Cascadle prototype (a claude.ai artifact) and rebuilt on the same stack as Halfle and LangClang:
FastAPI + Jinja templates + vanilla JS (no build step), Postgres via SQLModel/Alembic, login through the shared
dharamgames account (login.dharamgames.com), Resend for the contact form, Sentry, self-hosted Umami analytics, all
in Docker Compose behind Caddy and Cloudflare. Deployment: [docs/deploy.md](docs/deploy.md). Backups:
[docs/backup-restore.md](docs/backup-restore.md).

## Layout

| Path | What it does |
| --- | --- |
| `game.py` | The rules, no database: Wordle colours, guesses, the pour, what the page may see |
| `daily.py` | The day clock (rolls over at midnight UTC+`PUZZLE_UTC_OFFSET_HOURS`), which pair each day plays, saved progress, practice games, player stats |
| `puzzle.py` | Loads `data/puzzles.json`, the numbered daily pairs |
| `app.py` | FastAPI app: middleware, pages (`/`, `/practice`), the game API, login/account/contact routes, `/healthz` |
| `cache.py` | Per-worker TTL cache: each day's pair stays in memory for 60 s |
| `stats.py` | Admin player stats (`/admin/stats`); finished days frozen into summary tables |
| `admin.py` | `/admin` puzzle review (needs `ADMIN_TOKEN`): upvote queues a pair for the next free day, downvote keeps it out |
| `models.py`, `migrations/`, `migrate.py` | Database tables and their Alembic migrations |
| `identity.py`, `auth.py`, `sso.py`, `accounts.py` | Anonymous `pid` cookie, login through login.dharamgames.com, data export, deletion when the login site says so |
| `contact.py`, `ratelimit.py`, `observability.py` | Contact form via Resend, per-player/IP limits, JSON logs + Sentry |
| `jobs.py`, `retention.py`, `backup/` | Nightly retention (anonymous games > 30 days) and encrypted backups to R2 |
| `templates/`, `static/` | Pages, `game.js` (boards, keyboard, the tether animation), styles, self-hosted fonts |
| `data/answers.txt`, `data/allowed.txt` | Answer words (949) and every accepted guess (14,854), from the Cascadle prototype |
| `tools/build_puzzles.py` | The offline pair builder |

The server owns the game. The page gets the guesses, their colours and what the pour did; every guess goes to
`POST /api/daily/guess` and the pour to `POST /api/daily/pour`. The answers stay on the server until the game is
over (Word 1 once it's solved). Requests name the game they're about: `?day=` (the daily puzzle on screen, so a game
open across midnight keeps its puzzle for an hour), `?practice=1`, or `?n=` (the admin reviewing puzzle n).

Each day's pair is picked the first time that day is played and saved in `daily_schedule`: the first upvoted pair
from the admin queue, otherwise a random one that isn't downvoted and hasn't been played. Practice games use a fresh
random pair of answer words each time (one per player, replaced by "New pair") and never count in any stats.

## Running it locally

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export SECRET_KEY=$(openssl rand -hex 32) DATABASE_URL=sqlite:///fallback.db
.venv/bin/python migrate.py
.venv/bin/uvicorn app:app --port 8050 --reload   # http://localhost:8050
.venv/bin/python -m pytest -q                    # tests
```

Add `ADMIN_TOKEN=<anything>` to try `/admin`. Port 8050 keeps clear of City Wordle (8000), the login site (8030) and
Halfle/LangClang (8020/8040). After CSS/JS edits, touch `app.py` so the `STATIC_V` cache-buster refreshes.

The full stack, as on a droplet: `cp .env.example .env`, fill in `SECRET_KEY`, then `docker compose up -d --build`
(set `WEB_PORT` / `DB_PORT` in `.env` if another game is running on the same machine).

Login needs a login site: without `CLIENT_SECRET_TETHERLE` the account icon is hidden and everything else works. To
try login on a laptop, run the `dharamgames-login` app locally (its README, port 8030) and set, here,
`LOGIN_URL=http://localhost:8030`, `SSO_CLIENT_ID=localtest`, `SITE_URL=http://localhost:8050`,
`CLIENT_SECRET_LOCALTEST=<the same value as there>`. Open `http://localhost:8050` (not 127.0.0.1).

## Puzzles

```sh
.venv/bin/python tools/build_puzzles.py --count 730 --epoch 2026-12-01   # before launch only
.venv/bin/python tools/build_puzzles.py --count 1095 --append            # more, after launch
```

`--epoch` is the date of puzzle No. 1. **Set it to the launch date before going live and never change it
afterwards**, or everyone's puzzle numbers shift (edit `"epoch"` in `data/puzzles.json`; no rebuild needed). A
rebuild without `--append` (another `--seed`, a changed `data/answers.txt`) renumbers every puzzle and voids the
admin votes; after launch, only append. If the calendar ever runs out of unplayed pairs, pairs repeat and Sentry
gets an alert.

Every pair shares at least two letters (so a pour can carry something) and differs in at least two; no answer
word repeats until all 949 have been used.

## Changing the database

Edit `models.py`, then `.venv/bin/alembic revision --autogenerate -m "what changed"`, read the generated file in
`migrations/versions/`, and commit it. `entrypoint.sh` applies it on the next deploy.
