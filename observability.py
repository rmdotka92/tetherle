"""Logs and error reporting: one JSON object per log line, plus Sentry.

Log format. Every line on stderr (what `docker compose logs web` shows) is one
JSON object, e.g.

    {"time": "2026-10-19T22:00:03Z", "level": "error", "area": "healthz",
     "msg": "database check failed", "error": "OperationalError: ...",
     "request": "a91f3c"}

`area` is the logger name ("daily", "ratelimit", ...; uvicorn's own messages
come out as "server"). Fields passed with `extra={...}` become top-level keys.
log_config.json wires the same formatter into uvicorn, so even the process
that supervises the workers writes this format.

Request lines. There is deliberately no line per request: at launch traffic
that would push everything else out of Docker's ~50 MB log window within an
hour or two. Instead `RequestLogMiddleware` writes a line only for requests
that failed (5xx) or were slow (> SLOW_SECONDS) — rate-limit refusals are
logged by ratelimit.py — and
each worker writes one "traffic" summary per minute (request count, status
mix, median / p95 / slowest time). Every request gets a short random id,
returned as the X-Request-ID header (not on a crash's bare 500 page, which
Starlette's outermost error handler writes) and attached to its log lines and its
Sentry report, so the two can be matched up.

Sentry. Off unless SENTRY_DSN is set (local runs and tests never send
anything). Reports unhandled exceptions, error-level log lines, and warnings
logged with `extra={"alert": True}` (a few deliberate "a human should look at
this" cases, e.g. a puzzle generated on demand because a day was left unset).
Ordinary warnings — rate-limit notices, rejected login tokens — and lines
logged with `extra={"log_only": True}` stay in the logs only. Privacy: no IPs, cookies, query strings or request bodies are sent;
the player is identified by the same short hash the rate limiter logs.
"""

import contextvars
import hashlib
import json
import logging
import logging.config
import math
import os
import secrets
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

LOG_CONFIG_FILE = Path(__file__).parent / "log_config.json"

SLOW_SECONDS = 1.0
SUMMARY_SECONDS = 60

# Request headers a Sentry report may keep. Everything else (cookies, the
# client-IP headers Caddy / Cloudflare add, ...) is dropped.
_SENTRY_KEEP_HEADERS = {"user-agent", "referer", "accept-language", "content-type"}

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)

log = logging.getLogger("requests")

# Attributes every LogRecord has; anything else on a record came from `extra=`.
_STANDARD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}
# Not printed: control flags for Sentry (see _scrub), and uvicorn's duplicate
# of the message with terminal colour codes.
_FLAGS = {"alert", "log_only", "color_message"}
_AREA_ALIASES = {"uvicorn.error": "server", "uvicorn": "server"}


def fingerprint(value: str) -> str:
    """Short stable hash, so logs and Sentry can tell players apart without
    storing the raw id. Same scheme as ratelimit._fingerprint."""
    return hashlib.sha256(value.encode()).hexdigest()[:10]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "level": record.levelname.lower(),
            "area": _AREA_ALIASES.get(record.name, record.name),
            "msg": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id:
            entry["request"] = request_id
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and key not in _FLAGS:
                entry[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc, _ = record.exc_info
            entry["error"] = f"{exc_type.__name__}: {exc}"
            entry["trace"] = "".join(traceback.format_exception(*record.exc_info))
        return json.dumps(entry, default=str, ensure_ascii=False)


def setup_logging() -> None:
    """Apply log_config.json. Idempotent; called on app import and by the
    one-off scripts entrypoint.sh runs before uvicorn starts."""
    with open(LOG_CONFIG_FILE) as f:
        logging.config.dictConfig(json.load(f))


# --- Sentry ------------------------------------------------------------- #

def _scrub(event, hint):
    record = (hint or {}).get("log_record")
    if record is not None:
        if getattr(record, "log_only", False):
            return None
        if record.levelno < logging.ERROR and not getattr(record, "alert", False):
            return None  # an ordinary warning: logs only
    request = event.get("request")
    if request:
        headers = request.get("headers") or {}
        request["headers"] = {k: v for k, v in headers.items() if k.lower() in _SENTRY_KEEP_HEADERS}
        for key in ("cookies", "query_string", "data", "env"):
            request.pop(key, None)
        if "url" in request:
            request["url"] = request["url"].split("?", 1)[0]
    user = event.get("user") or {}
    event["user"] = {"id": user["id"]} if "id" in user else {}
    return event


def init_sentry(release: str | None = None) -> bool:
    """Turn Sentry on when SENTRY_DSN is set. Returns whether it is on."""
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
        release=release,
        send_default_pii=False,
        max_request_body_size="never",
        traces_sample_rate=0,
        # Warnings become events only with extra={"alert": True} (see _scrub);
        # info and up still ride along as breadcrumbs ("what happened before").
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.WARNING)],
        before_send=_scrub,
    )
    logging.getLogger("observability").info("sentry enabled")
    return True


def _tag_sentry(request_id: str, player_id: str | None) -> None:
    try:
        import sentry_sdk
    except ImportError:
        return
    scope = sentry_sdk.get_isolation_scope()
    scope.set_tag("request", request_id)
    if player_id:
        scope.set_user({"id": fingerprint(player_id)})


# --- Per-request middleware --------------------------------------------- #

class _Traffic:
    """One worker's request counts for the current minute."""

    def __init__(self):
        self.reset(time.monotonic())

    def reset(self, now: float) -> None:
        self.started = now
        self.durations: list[float] = []
        self.statuses = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
        self.static = 0
        self.slowest_path = ""

    def add(self, path: str, status: int, seconds: float) -> None:
        if path.startswith("/static"):
            self.static += 1
            return
        if not self.durations or seconds > max(self.durations):
            self.slowest_path = path
        self.durations.append(seconds)
        bucket = f"{min(max(status // 100, 2), 5)}xx"
        self.statuses[bucket] += 1

    def flush_if_due(self, now: float) -> None:
        if now - self.started < SUMMARY_SECONDS:
            return
        if self.durations or self.static:
            ms = sorted(round(d * 1000) for d in self.durations)
            log.info(
                "traffic",
                extra={
                    "seconds": round(now - self.started),
                    "requests": len(ms),
                    "static": self.static,
                    **self.statuses,
                    "median_ms": ms[len(ms) // 2] if ms else 0,
                    "p95_ms": ms[min(len(ms) - 1, math.ceil(len(ms) * 0.95) - 1)] if ms else 0,
                    "slowest_ms": ms[-1] if ms else 0,
                    "slowest_path": self.slowest_path,
                    "worker": os.getpid(),
                },
            )
        self.reset(now)


traffic = _Traffic()


class RequestLogMiddleware:
    """Plain ASGI middleware (not @app.middleware) so it sees the real status
    even when a route raises. Add it last, so it wraps everything else."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request_id = secrets.token_hex(3)
        token = request_id_var.set(request_id)
        path = scope.get("path", "")
        started = time.monotonic()
        status = 500

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-request-id", request_id.encode())
                ]
            await send(message)

        error = None
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            status, error = 500, f"{type(exc).__name__}: {exc}"
            raise
        finally:
            seconds = time.monotonic() - started
            # request.state writes into scope["state"] (identity.py sets it).
            player_id = scope.get("state", {}).get("player_id")
            if status >= 500:
                _tag_sentry(request_id, player_id)
            self._log(scope, path, status, seconds, error, player_id)
            if path != "/healthz":
                traffic.add(path, status, seconds)
                traffic.flush_if_due(time.monotonic())
            # On an exception, keep the id set: uvicorn logs the traceback
            # after we return, in this same request task, and should carry it.
            if error is None:
                request_id_var.reset(token)

    @staticmethod
    def _log(scope, path, status, seconds, error, player_id) -> None:
        fields = {"method": scope.get("method"), "path": path, "status": status,
                  "ms": round(seconds * 1000)}
        if player_id:
            fields["player"] = fingerprint(player_id)
        if error:
            fields["error"] = error
        if status >= 500:
            # log_only: Sentry already gets the exception (or the route's own
            # error line), with the request id as a tag.
            log.error("request failed", extra={**fields, "log_only": True})
        elif seconds > SLOW_SECONDS:
            log.warning("slow request", extra=fields)
