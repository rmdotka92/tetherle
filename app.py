import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

import accounts
import admin
import auth
import contact
import daily
import identity
import observability
import puzzle
import ratelimit
import sso
import stats
from database import POOL_TIMEOUT, SessionDep, check_connection_budget, engine

# JSON log lines + Sentry (observability.py). Logging first, so everything
# below — including the lifespan's startup messages — uses the format.
observability.setup_logging()
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The schema is NOT created here: `python migrate.py` (entrypoint.sh, or by
    # hand for a local run) owns it.
    check_connection_budget(
        workers=int(os.environ.get("WEB_CONCURRENCY", "1")),
        instances=int(os.environ.get("APP_INSTANCES", "1")),
    )
    with Session(engine) as session:
        auth.seed_special_access_from_env(session)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Registered before the identity middleware so it runs *inside* it (Starlette
# wraps later-added middleware around earlier ones): the per-player limits
# need request.state.player_id already set. See ratelimit.py.
app.middleware("http")(ratelimit.middleware)
app.middleware("http")(identity.player_id_middleware)
app.middleware("http")(auth.login_cookie_middleware)


@app.middleware("http")
async def silent_sign_in(request: Request, call_next):
    """A visitor who isn't logged in here is sent to login.dharamgames.com
    once (then not again for 12 hours): if they're logged in there, through
    another game, they come back logged in without typing anything. See
    sso.wants_silent_check for who is left alone (bots, /api, legal pages)."""
    if sso.wants_silent_check(request, logged_in=auth.get_account(request) is not None):
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return sso.login_redirect(target, silent=True)
    return await call_next(request)


# Added last = outermost: times every request (rate-limit refusals included)
# and gives it the id its log lines carry.
app.add_middleware(observability.RequestLogMiddleware)


@app.exception_handler(PoolTimeout)
async def pool_exhausted(request: Request, exc: PoolTimeout):
    """Every database connection stayed busy for DB_POOL_TIMEOUT seconds
    (database.py): the site is overloaded. Tell the player to retry instead
    of showing an error page, and alert (Sentry) — the sign that it's time
    for more capacity. The `ok: false` + `reason` shape is what game.js
    shows as a message."""
    log.error(
        "database connection pool exhausted: no free connection within %ss",
        POOL_TIMEOUT, extra={"path": request.url.path},
    )
    headers = {"Retry-After": "5"}
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"ok": False, "reason": "Very busy right now — try again in a few seconds."},
            status_code=503, headers=headers,
        )
    return PlainTextResponse(
        "Tetherle is very busy right now. Please reload the page in a few seconds.",
        status_code=503, headers=headers,
    )


class CachedStaticFiles(StaticFiles):
    """StaticFiles + Cache-Control. Assets requested with ?v=<STATIC_V> (the
    CSS/JS the templates link) get a year-long immutable cache: the URL changes
    on every deploy, so browsers/Cloudflare can never serve a stale copy. The
    rest get a shorter cache in case a file is replaced in place."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
            if "v" in query:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=86400"
        return response


app.mount("/static", CachedStaticFiles(directory="static"), name="static")
app.include_router(admin.router)
templates = Jinja2Templates(directory="templates")

STATIC_DIR = Path(__file__).parent / "static"

# Cache-busting token for static assets. Recomputed on startup (i.e. per image
# build / container restart) from the newest file mtime, so a redeploy forces
# browsers to re-fetch CSS/JS instead of serving a stale copy.
STATIC_V = str(int(max((f.stat().st_mtime for f in STATIC_DIR.rglob("*") if f.is_file()), default=0)))
# The same token labels the deploy in Sentry ("first seen in release ...").
observability.init_sentry(release=STATIC_V)

# Canonical origin, used for <link rel="canonical">, Open Graph URLs and the
# sitemap. No trailing slash. Override per environment (staging, local).
SITE_URL = os.environ.get("SITE_URL", "https://tetherle.com").rstrip("/")

# Visitor analytics (self-hosted Umami at stats.dharamgames.com, shared by all
# dharamgames games). Off unless ANALYTICS_WEBSITE_ID is set, so local dev and
# tests never send anything. The script is loaded from our own domain
# (/_p/t.js), and Caddy passes /_p/* on to the analytics droplet over
# DigitalOcean's private network: ad blockers don't recognise it there.
# `domains` makes the script ignore any other host (a laptop, staging).
ANALYTICS_WEBSITE_ID = os.environ.get("ANALYTICS_WEBSITE_ID", "").strip()
ANALYTICS_SCRIPT_SRC = os.environ.get("ANALYTICS_SCRIPT_SRC", "/_p/t.js").strip()
_site_host = urlparse(SITE_URL).hostname or ""
ANALYTICS = {
    "website_id": ANALYTICS_WEBSITE_ID,
    "script_src": ANALYTICS_SCRIPT_SRC,
    "domains": f"{_site_host},www.{_site_host}" if _site_host else "",
}


def page_context(request: Request | None = None, **extra) -> dict:
    """Context every full HTML page needs: cache-busting token, canonical
    origin, the current year for the footer's copyright line, the analytics
    settings (partials/analytics.html), and (when a request is given) the
    logged-in-account display state the account icon and /login page render
    server-side."""
    ctx = {
        "static_v": STATIC_V,
        "site_url": SITE_URL,
        "current_year": datetime.now(timezone.utc).year,
        "auth_enabled": auth.AUTH_ENABLED,
        "account_logged_in": False,
        "account_email": None,
        "analytics": ANALYTICS,
        "contact_email": contact.CONTACT_EMAIL,
    }
    if request is not None and auth.AUTH_ENABLED:
        account = auth.get_account(request)
        if account:
            ctx["account_logged_in"] = True
            ctx["account_email"] = account["email"]
    ctx.update(extra)
    return ctx


# --- Pages --------------------------------------------------------------- #

def _date_label(d: date) -> str:
    # The masthead's dateline, e.g. "Friday, October 23, 2026" (English
    # names: the container runs in the C locale).
    return f"{d:%A}, {d:%B} {d.day}, {d.year}"


@app.get("/")
def home(request: Request, session: SessionDep):
    """Today's puzzle (or yesterday's, for a player still finishing it: see
    daily.playing_date). The state is rendered into the page so it draws with
    no extra request; game.js takes over from there."""
    d = daily.playing_date(session, request.state.player_id)
    state = daily.play_state(session, request.state.player_id, d)
    return templates.TemplateResponse(
        request, "index.html", page_context(request, state=state, date_label=_date_label(d))
    )


@app.get("/practice")
def practice_page(request: Request, session: SessionDep):
    """The player's practice game: a random pair, as many as they like
    (daily.new_practice). Not counted anywhere."""
    state = daily.play_state(session, request.state.player_id, daily.PRACTICE_KEY)
    return templates.TemplateResponse(
        request, "index.html", page_context(request, state=state, date_label="Practice game")
    )


@app.get("/admin")
def admin_page(request: Request, session: SessionDep, n: int | None = None, error: int = 0):
    """Puzzle review: the game page for puzzle `n` (default: a random one not
    yet reviewed) with the admin bar on top. Without the token cookie, the
    login form. No analytics on either."""
    admin.require_enabled()
    no_analytics = {"analytics": None}
    if not admin.is_admin(request):
        return templates.TemplateResponse(
            request, "admin_login.html", page_context(request, error=bool(error), **no_analytics),
            status_code=401,
        )
    if n not in puzzle.PUZZLES:
        n = admin.next_to_review(session)
    if n is None:
        return templates.TemplateResponse(
            request, "admin_done.html",
            page_context(request, review=admin.review_context(session, None), **no_analytics),
        )
    state = daily.play_state(session, request.state.player_id, daily.review_key(n))
    return templates.TemplateResponse(
        request, "index.html",
        page_context(request, state=state, date_label="Puzzle review",
                     review=admin.review_context(session, n), **no_analytics),
    )


@app.get("/about")
def about(request: Request):
    return templates.TemplateResponse(request, "about.html", page_context(request))


@app.get("/impressum")
def impressum(request: Request):
    return templates.TemplateResponse(request, "impressum.html", page_context(request))


@app.get("/datenschutz")
def datenschutz(request: Request):
    return templates.TemplateResponse(request, "datenschutz.html", page_context(request))


@app.get("/privacy")
def privacy(request: Request):
    # English translation of /datenschutz, which stays the binding version.
    return templates.TemplateResponse(request, "privacy.html", page_context(request))


@app.get("/contact")
def contact_page(request: Request):
    return templates.TemplateResponse(
        request, "contact.html", page_context(request, contact_enabled=contact.ENABLED)
    )


class ContactBody(BaseModel):
    name: str = ""
    email: str = ""
    message: str = ""
    # The hidden trap field (see contact.py): only bots fill it in.
    website: str = ""


@app.post("/api/contact")
def contact_send(body: ContactBody):
    if body.website:
        return {"ok": True}  # a bot: pretend it worked, send nothing
    if not contact.ENABLED:
        return JSONResponse(
            {"reason": f"The form isn't available right now — please email {contact.CONTACT_EMAIL}."},
            status_code=503,
        )
    name = " ".join(body.name.split())
    email = body.email.strip()
    message = body.message.strip()
    reason = contact.validate(name, email, message)
    if reason:
        return JSONResponse({"reason": reason}, status_code=400)
    try:
        contact.send(name, email, message)
    except contact.SendFailed as e:
        log.error("contact form: sending failed: %s", e)
        return JSONResponse(
            {"reason": f"Your message couldn't be sent — please email {contact.CONTACT_EMAIL} instead."},
            status_code=502,
        )
    return {"ok": True}


# --- Account / login ----------------------------------------------------- #
# Logging in happens at login.dharamgames.com; sso.py has the handshake.

@app.get("/login")
def login_page(request: Request, session: SessionDep):
    """Logged in: the account page. Logged out: on to the login site, which
    sends the player back to /sso/callback."""
    ctx = page_context(request, account_url=sso.ACCOUNT_URL)
    # An ld_user cookie left on a device after the account was deleted: the
    # pid no longer belongs to any account, so this device is logged out.
    stale = ctx["account_logged_in"] and not accounts.current_user(
        session, request.state.player_id
    )
    if not auth.AUTH_ENABLED or (ctx["account_logged_in"] and not stale):
        return templates.TemplateResponse(request, "login.html", ctx)
    response = sso.login_redirect("/")
    if stale:
        auth.clear_cookie(response)
    return response


@app.get("/sso/callback")
def sso_callback(request: Request, session: SessionDep, code: str = "", state: str = "",
                 error: str = ""):
    """The browser coming back from the login site: with a one-time `code`
    (logged in there), or with `error=login_required` (the silent check found
    nobody logged in)."""
    pending = sso.read_state(request, state)
    if pending is None:
        # No or wrong state cookie: a stale link, or a browser that blocks
        # cookies. The marker in the address stops the silent check from
        # sending such a browser round again.
        log.warning("sso callback without a matching state", extra={"log_only": True})
        response = RedirectResponse(f"/?{sso.NO_COOKIE_PARAM}=0", status_code=302)
    else:
        response = RedirectResponse(sso.safe_next(pending.get("n")), status_code=302)
    response.headers["Cache-Control"] = "no-store"
    sso.clear_state(response)

    account = sso.exchange_code(code) if pending is not None and code else None
    if account is None:
        if pending is not None and not code and error != "login_required":
            log.warning("sso callback: the login site answered error=%s", error[:50])
        sso.mark_checked(response)
        return response

    app_user, is_new = auth.get_or_create_app_user(
        session, account["account_id"], account["email"], request.state.player_id
    )
    request.state.player_id = app_user.canonical_player_id  # see identity.player_id_middleware
    identity.set_cookie(response, app_user.canonical_player_id)
    auth.set_cookie(response, app_user.id, app_user.email, account["session_id"])
    log.info("logged in%s", " (new account)" if is_new else "", extra={"new": is_new})
    return response


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    """Log this device out here. The page then follows `next`, where the
    login site ends its own session and sends the player back."""
    request.state.player_id = auth.log_out(response)  # see identity.player_id_middleware
    sso.mark_checked(response)
    return {"ok": True, "next": sso.logout_url() if auth.AUTH_ENABLED else "/"}


async def _raw_body(request: Request) -> bytes:
    return await request.body()


@app.post("/internal/account-deleted")
def account_deleted(request: Request, session: SessionDep,
                    body: Annotated[bytes, Depends(_raw_body)]):
    """Called by the login site when a dharamgames account is deleted (GDPR
    Art. 17): delete everything this game holds for it. Signed with the
    shared secret; answers 200 once the data is gone, also when there was
    none, so the login site can safely call again."""
    if len(body) > 2000 or not sso.verify_webhook(
        request.headers.get("x-dg-timestamp"), request.headers.get("x-dg-signature"), body
    ):
        log.warning("account-deleted call refused: bad or old signature")
        return JSONResponse({"error": "invalid signature"}, status_code=401)
    try:
        account_id = json.loads(body).get("account_id")
    except (ValueError, AttributeError):
        account_id = None
    if not isinstance(account_id, str) or not account_id:
        return JSONResponse({"error": "account_id missing"}, status_code=400)
    try:
        found = accounts.delete_by_account_id(session, account_id)
    except SQLAlchemyError:
        return JSONResponse({"error": "not deleted, call again"}, status_code=500)
    return {"ok": True, "found": found}


@app.get("/api/account/export")
def account_export(request: Request, session: SessionDep):
    """The logged-in player's data as a JSON download (GDPR Art. 15)."""
    user = accounts.current_user(session, request.state.player_id)
    if user is None:
        return JSONResponse({"reason": "Log in to download your data"}, status_code=401)
    data = accounts.export_data(session, user)
    filename = f"tetherle-data-{datetime.now(timezone.utc).date().isoformat()}.json"
    return Response(
        json.dumps(data, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --- Health check ------------------------------------------------------ #

@app.api_route("/healthz", methods=["GET", "HEAD"])
def healthz():
    """For uptime checks, the Docker healthcheck and (later) a load balancer.
    200 when this worker can reach Postgres, 503 when it can't. The response
    never carries the exception text; that goes to the logs only."""
    headers = {"Cache-Control": "no-store"}
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        log.error("healthz: database check failed", exc_info=exc)
        return JSONResponse(
            {"status": "error", "db": "unreachable"}, status_code=503, headers=headers
        )
    return JSONResponse({"status": "ok", "db": "ok"}, headers=headers)


# --- Crawler files ---------------------------------------------------- #

@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /admin\n"
        "Disallow: /practice\n"
        "Disallow: /healthz\n"
        f"\nSitemap: {SITE_URL}/sitemap.xml\n"
    )
    return PlainTextResponse(body)


@app.get("/sitemap.xml")
def sitemap_xml():
    today = daily.current_puzzle_date().isoformat()
    urls = [
        (f"{SITE_URL}/", "daily", "1.0"),
        (f"{SITE_URL}/about", "monthly", "0.4"),
        (f"{SITE_URL}/impressum", "yearly", "0.2"),
        (f"{SITE_URL}/contact", "yearly", "0.2"),
        (f"{SITE_URL}/datenschutz", "yearly", "0.2"),
        (f"{SITE_URL}/privacy", "yearly", "0.2"),
    ]
    entries = "".join(
        f"<url><loc>{loc}</loc><lastmod>{today}</lastmod>"
        f"<changefreq>{freq}</changefreq><priority>{prio}</priority></url>"
        for loc, freq, prio in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{entries}</urlset>"
    )
    return Response(xml, media_type="application/xml")


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    return RedirectResponse("/static/favicon.svg", status_code=301)


@app.get("/admin/stats")
def admin_stats_page(request: Request, session: SessionDep, days: int = 14):
    """Player stats, as in City Wordle (stats.py, admin.stats_view)."""
    admin.require_enabled()
    if not admin.is_admin(request):
        return templates.TemplateResponse(
            request, "admin_login.html", page_context(request, analytics=None), status_code=401,
        )
    if days not in admin.STATS_DAY_CHOICES:
        days = 14
    view = admin.stats_view(stats.stats_window(session, days))
    return templates.TemplateResponse(
        request, "admin_stats.html",
        page_context(request, analytics=None, **view, num_days=days, day_choices=admin.STATS_DAY_CHOICES),
    )


# --- Game API ---------------------------------------------------------- #

class PuzzleClosed(Exception):
    """A game request naming a day whose puzzle can't be played any more."""


@app.exception_handler(PuzzleClosed)
def _puzzle_closed(request: Request, exc: PuzzleClosed):
    return JSONResponse({"reason": "This puzzle has ended"}, status_code=410)


def _puzzle_date(request: Request, session: Session, n: int | None, day: date | None = None,
                 practice: bool = False) -> date:
    """The game a request is about. The page names it: `practice`, the `day`
    on screen (a game open across the reset carries on with its own puzzle
    until the grace period ends, daily.is_open), or puzzle `n` for the admin
    (admin.py). Without any, the player's current daily puzzle."""
    if practice:
        return daily.PRACTICE_KEY
    if day is not None:
        if not daily.is_open(day):
            raise PuzzleClosed()
        return day
    return daily.puzzle_date(
        session, request.state.player_id, n, allow_n=n is not None and admin.is_admin(request)
    )


@app.get("/api/daily")
def daily_state(request: Request, session: SessionDep, n: int | None = None, day: date | None = None,
                practice: bool = False):
    """The game's state: the player's current puzzle, the open `day` the page
    names, their practice game, or puzzle `n` for the admin (as on every
    route below)."""
    return daily.play_state(session, request.state.player_id,
                            _puzzle_date(request, session, n, day, practice))


class GuessBody(BaseModel):
    word: str


@app.post("/api/daily/guess")
def daily_guess(request: Request, body: GuessBody, session: SessionDep, n: int | None = None,
                day: date | None = None, practice: bool = False):
    """One guess on the board being played. The colours come back with the
    whole new state, so the client never works anything out for itself."""
    return daily.guess(session, request.state.player_id,
                       _puzzle_date(request, session, n, day, practice), body.word[:20])


class PourBody(BaseModel):
    row: int


@app.post("/api/daily/pour")
def daily_pour(request: Request, body: PourBody, session: SessionDep, n: int | None = None,
               day: date | None = None, practice: bool = False):
    """Pour Word 1 row `row` into Word 2 (the game's one pour)."""
    return daily.pour(session, request.state.player_id,
                      _puzzle_date(request, session, n, day, practice), body.row)


@app.post("/api/practice/new")
def practice_new(request: Request, session: SessionDep):
    """A fresh practice game, replacing the old one."""
    return daily.new_practice(session, request.state.player_id)


@app.get("/api/daily/stats")
def daily_player_stats(request: Request, session: SessionDep, day: date | None = None):
    """The current player's stats for the result panel. The comparison with
    other players on the puzzle just finished (`day`, if still open, else
    today's; only present when there's one to show) is for everyone.
    Lifetime stats are account-only: anonymous players get just the flags (the
    panel shows them a log-in prompt instead), since their games are deleted
    after RETENTION_DAYS (see retention.py) and never add up to a history."""
    player_id = request.state.player_id
    flags = {"logged_in": auth.is_logged_in(session, player_id),
             "auth_enabled": auth.AUTH_ENABLED}
    d = day if day is not None and daily.is_open(day) else daily.current_puzzle_date()
    flags.update(daily.comparison(session, player_id, d) or {})
    if not flags["logged_in"]:
        return flags
    return {**daily.player_stats(session, player_id), **flags}
