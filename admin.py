"""Token-gated admin: reviewing puzzles for the daily queue.

The admin opens /admin, plays (or just looks at) a random puzzle that hasn't
been reviewed yet, and votes. Up puts it at the end of the queue: the next day
with no puzzle yet plays the first one (daily.puzzle_for). The queue can be
reordered (↑/↓ in the admin summary), e.g. easier puzzles early in the week. Down keeps it out
of the random picks. Each vote moves on to another puzzle, so one sitting can
be one puzzle or fifty.

Enabled only when the ADMIN_TOKEN env var is set; without it every route here
404s. With it, access needs the token via an `admin_token` cookie (set by
POST /admin/login) or an X-Admin-Token header. Never via the URL: a query
string lands in proxy/CDN logs and browser history. Same scheme as City
Wordle's and Halfle's admin.py.

The review page itself is rendered in app.py (it is the game page plus an
admin bar, so it needs app.page_context); this module holds the checks, the
data it shows, and the routes that change anything.
"""

import os
import random
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlmodel import Session, select

import daily
import puzzle
import stats
from database import SessionDep
from models import DailySchedule, PuzzleReview

router = APIRouter()

ADMIN_COOKIE = "admin_token"
ADMIN_COOKIE_MAX_AGE = 60 * 60 * 24 * 30
# Same switch as the player cookies (identity.py / auth.py): true once served
# over HTTPS, false for local http://localhost.
_COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"


def _token() -> str:
    return os.environ.get("ADMIN_TOKEN") or ""


def enabled() -> bool:
    return bool(_token())


def _matches(supplied: str) -> bool:
    expected = _token()
    return bool(expected) and bool(supplied) and secrets.compare_digest(supplied, expected)


def is_admin(request: Request) -> bool:
    supplied = request.cookies.get(ADMIN_COOKIE) or request.headers.get("X-Admin-Token") or ""
    return _matches(supplied)


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(status_code=404)


def _require_admin(request: Request) -> None:
    require_enabled()
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="Bad or missing admin token")


# --- what the review page shows --------------------------------------------- #

def _valid_reviews(session: Session) -> dict[int, PuzzleReview]:
    return {r.puzzle_number: r for r in session.exec(select(PuzzleReview)).all() if daily.review_valid(r)}


def _played(session: Session) -> set[int]:
    return set(session.exec(select(DailySchedule.puzzle_number)).all())


def next_to_review(session: Session, *, skip: int | None = None) -> int | None:
    """A random puzzle with no vote that no day has played yet, or None."""
    done = set(_valid_reviews(session)) | _played(session)
    pool = sorted(set(puzzle.PUZZLES) - done - {skip})
    return random.choice(pool) if pool else None


def _brief(n: int) -> dict:
    w1, w2 = puzzle.PUZZLES[n]
    return {"n": n, "w1": w1.upper(), "w2": w2.upper()}


def review_context(session: Session, n: int | None) -> dict:
    """The admin bar's data for puzzle `n`: its answer, its vote (if any), the
    tallies, the queue and what today and tomorrow play."""
    reviews = _valid_reviews(session)
    played = _played(session)
    q = daily.queue(session)
    # Today and tomorrow: picked already, or what midnight will pick (a day
    # with no puzzle yet takes the next one from the queue, else a random one).
    today = daily.current_puzzle_date()
    upcoming, next_q = [], 0
    for d in (today, today + timedelta(days=1)):
        row = session.get(DailySchedule, d)
        day = {"label": "Today" if d == today else "Tomorrow", "pending": row is None}
        if row:
            day.update(puzzle=_brief(row.puzzle_number), source=row.source)
        elif next_q < len(q):
            day.update(puzzle=_brief(q[next_q].puzzle_number), source="queue", slot=next_q)
            next_q += 1
        else:
            day.update(puzzle=None, source="random")
        upcoming.append(day)
    p = puzzle.PUZZLES.get(n)
    return {
        "puzzle": _brief(n) if p else None,
        "verdict": reviews[n].verdict if n in reviews else None,
        "played": n in played,
        "counts": {
            "up": sum(r.verdict == "up" for r in reviews.values()),
            "down": sum(r.verdict == "down" for r in reviews.values()),
            "left": len(set(puzzle.PUZZLES) - set(reviews) - played),
            "total": puzzle.COUNT,
        },
        "queue": [dict(_brief(r.puzzle_number), plays=_day_label(d))
                  for r, d in zip(q, _queue_dates(session, today, len(q)))],
        "upcoming": upcoming,
    }


def _queue_dates(session: Session, today, count: int) -> list:
    """The day each queue slot will play: the first day from today with no
    puzzle picked yet, then one a day after it. (A day nobody opens never
    picks, which would push the rest back a day, but the site has players.)"""
    d = today
    while session.get(DailySchedule, d) is not None:
        d += timedelta(days=1)
    return [d + timedelta(days=i) for i in range(count)]


def _day_label(d) -> str:
    """The day a queue slot plays."""
    return d.strftime('%a %-d %b')


# --- routes ----------------------------------------------------------------- #

class PuzzleBody(BaseModel):
    n: int


class ReviewBody(PuzzleBody):
    verdict: Literal["up", "down"]


@router.post("/api/admin/review")
def review(request: Request, body: ReviewBody, session: SessionDep):
    """Vote on puzzle `n` (a second vote replaces the first) and get the next
    puzzle to review, or null when none are left."""
    _require_admin(request)
    p = puzzle.PUZZLES.get(body.n)
    if p is None:
        raise HTTPException(status_code=422, detail="No such puzzle")
    row = session.get(PuzzleReview, body.n) or PuzzleReview(puzzle_number=body.n, verdict=body.verdict,
                                                            w1=p[0], w2=p[1])
    row.verdict, row.w1, row.w2 = body.verdict, p[0], p[1]
    row.reviewed_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    return {"ok": True, "next": next_to_review(session, skip=body.n)}


@router.post("/api/admin/unqueue")
def unqueue(request: Request, body: PuzzleBody, session: SessionDep):
    """Take a puzzle out of the queue without downvoting it: its vote is
    removed, so it can come up for review again."""
    _require_admin(request)
    row = session.get(PuzzleReview, body.n)
    if row is not None:
        session.delete(row)
        session.commit()
    return {"ok": True}


@router.post("/api/admin/replace-today")
def replace_today(request: Request, session: SessionDep):
    """Swap today's puzzle for the next one in the queue; today's games on
    the old one are reset (daily.replace_today)."""
    _require_admin(request)
    row = daily.replace_today(session)
    if row is None:
        raise HTTPException(status_code=409, detail="The queue is empty")
    return {"ok": True, "n": row.puzzle_number}


class QueueOrderBody(BaseModel):
    order: list[int]


@router.post("/api/admin/queue-order")
def queue_order(request: Request, body: QueueOrderBody, session: SessionDep):
    """Set the queue's order: `order` is every queued puzzle number, first to
    play first. It must match the queue exactly, so a stale tab (one from
    before a vote, a removal or a day starting) can't scramble it."""
    _require_admin(request)
    q = daily.queue(session)
    if sorted(body.order) != sorted(r.puzzle_number for r in q):
        raise HTTPException(status_code=409, detail="The queue has changed since this page loaded")
    rows = {r.puzzle_number: r for r in q}
    for i, n in enumerate(body.order):
        rows[n].queue_pos = i
        session.add(rows[n])
    session.commit()
    return {"ok": True}


# --- player stats (/admin/stats, route in app.py) ------------------------ #

STATS_DAY_CHOICES = (7, 14, 30, 90)


def _pct(part: int | None, whole: int) -> str:
    if part is None:
        return "…"  # that later day hasn't finished yet
    return f"{round(100 * part / whole)}%" if whole else "—"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def stats_view(window: dict) -> dict:
    """Shape stats.stats_window() for the template: display strings plus the
    bar heights for the two small charts."""
    days, puzzles = window["days"], window["puzzles"]
    finished = [d for d in days if not d["live"]]
    last7 = finished[:7]

    peak = max((d["players"] for d in days), default=0) or 1
    day_rows = [
        {
            "date": d["puzzle_date"].isoformat(),
            "live": d["live"],
            "players": d["players"],
            "bar_pct": round(100 * d["players"] / peak),
            "new": d["new_players"],
            "logged_in": _pct(d["logged_in"], d["players"]),
            "signups": d["signups"],
            "d1": "—" if d["live"] else _pct(d["d1_returned"], d["players"]),
            "d7": "—" if d["live"] else _pct(d["d7_returned"], d["players"]),
        }
        for d in days
    ]
    # Oldest → newest for the trend chart.
    trend = list(reversed(day_rows))

    puzzle_rows = []
    for s in puzzles:
        dist = s["guesses_dist"]
        top = max(dist, default=0) or 1
        won = s["won"]
        puzzle_rows.append({
            "date": s["puzzle_date"].isoformat(),
            "number": daily.day_number(s["puzzle_date"]),
            "file": s["puzzle_number"],
            "live": s["live"],
            "puzzle": f'{s["w1"].upper()} → {s["w2"].upper()}' if s["w1"] else "—",
            "players": s["players"],
            "solved": _pct(won, s["players"]),
            "lost_w1": _pct(s["lost_w1"], s["players"]),
            "lost_w2": _pct(s["lost_w2"], s["players"]),
            "unfinished": _pct(s["unfinished"], s["players"]),
            "poured": _pct(s["poured"], s["players"]),
            "avg_w1": f'{s["won_w1_guesses"] / won:.1f}' if won else "—",
            "avg_w2": f'{s["won_w2_guesses"] / won:.1f}' if won else "—",
            "median_time": _duration(s["median_solve_seconds"]),
            "dist": [
                {"guesses": f"{stats.MIN_GUESSES + i}{'+' if i == len(dist) - 1 else ''}",
                 "count": n, "pct": round(100 * n / top)}
                for i, n in enumerate(dist)
            ],
        })

    total_finished = sum(d["players"] for d in last7)
    return {
        "today": window["today"].isoformat(),
        "tiles": [
            {"label": "Players today (so far)", "value": f"{days[0]['players']:,}" if days else "0"},
            {"label": "Players yesterday", "value": f"{finished[0]['players']:,}" if finished else "—"},
            {
                "label": "Daily average, last 7 days",
                "value": f"{round(total_finished / len(last7)):,}" if last7 else "—",
            },
            {"label": "Sign-ups, last 7 days", "value": f"{sum(d['signups'] for d in days[:7]):,}"},
            # Yesterday's next-day return isn't known until today ends, so
            # this is the most recent day that has one: the day before.
            {
                "label": "Came back the next day"
                + (f" (players of {finished[1]['puzzle_date'].isoformat()})" if len(finished) > 1 else ""),
                "value": _pct(finished[1]["d1_returned"], finished[1]["players"])
                if len(finished) > 1 else "—",
            },
        ],
        "trend": trend,
        "days": day_rows,
        "puzzles": puzzle_rows,
    }


@router.post("/admin/login")
def admin_login(request: Request, token: str = Form("")):
    """The login form posts here, so the token travels in the request body —
    never in a URL. On success: set the cookie and redirect (303) to /admin,
    so a refresh doesn't re-submit the form."""
    require_enabled()
    token = token.strip()  # a token pasted on a phone often brings a space along
    if not _matches(token):
        return RedirectResponse("/admin?error=1", status_code=303)
    resp = RedirectResponse("/admin", status_code=303)
    resp.set_cookie(ADMIN_COOKIE, token, httponly=True, samesite="lax",
                    secure=_COOKIE_SECURE, max_age=ADMIN_COOKIE_MAX_AGE)
    return resp


@router.get("/admin/logout")
def admin_logout():
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(ADMIN_COOKIE)
    return resp
