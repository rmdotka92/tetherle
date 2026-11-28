"""Per-player and per-IP rate limits for the API.

Every rule is a "token bucket": each key (a player id or an IP address) gets
an allowance of `limit` requests that refills steadily over `period` seconds.
A request spends one token; with none left, the request is refused (429)
until enough has refilled. Short bursts up to `limit` are fine — a human
playing normally never gets near any of these numbers.

Two kinds of key, because each alone has a blind spot:
  * player id (`pid` cookie): precise, but a script that drops cookies gets a
    brand-new pid on every request (identity.resolve), so it's never limited.
  * IP address: catches that script, but schools, offices and mobile networks
    put many real players behind one IP — so per-IP numbers are generous.

The client IP comes from `X-Real-IP`, which Caddy sets on every request from
its own `{client_ip}` (Cloudflare's CF-Connecting-IP, trusted only when the
request really came from a Cloudflare address) and overwrites if a visitor
sends one. uvicorn only listens on 127.0.0.1, so nothing but Caddy can set
it. Without the header (local runs, tests) we fall back to the connection
address.

RATE_LIMIT_MODE:
  * "log" (default) — count and log who *would* be refused, refuse nobody.
    Lets real traffic (the rush right after the daily reset especially) show
    whether the numbers are right before anyone is blocked.
  * "enforce" — refuse with 429 + Retry-After.
  * "off" — skip entirely.

Counters live in each worker's memory, so with N uvicorn workers a client can
get up to N× the allowance, and a restart resets them. Good enough for
stopping scripts; moving the buckets to Redis makes them exact and shared
across instances (only _Buckets needs to change).
"""

import hashlib
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass

from fastapi.responses import JSONResponse

log = logging.getLogger("ratelimit")

MODE = os.environ.get("RATE_LIMIT_MODE", "log").strip().lower()
if MODE not in ("off", "log", "enforce"):
    raise RuntimeError(f"RATE_LIMIT_MODE must be off, log or enforce (got {MODE!r})")


@dataclass(frozen=True)
class Rule:
    name: str
    key: str  # "player" or "ip"
    limit: int
    period: float  # seconds for a full refill
    # Only responses with one of these statuses spend a token (e.g. failed
    # logins). None means every request spends one, up front.
    count_statuses: frozenset[int] | None = None


MINUTE = 60.0

# A move is one tap pair; a fast player makes a few a second at most.
DAILY_PLAYER = Rule("daily-player", "player", 60, MINUTE)
DAILY_IP = Rule("daily-ip", "ip", 600, MINUTE)
LOGIN_IP = Rule("login-ip", "ip", 10, MINUTE)
API_IP = Rule("api-ip", "ip", 600, MINUTE)
# Building the export reads every row a player has; nobody needs it often.
EXPORT_PLAYER = Rule("export-player", "player", 5, 60 * MINUTE)
# Each message is an email to a real inbox: plenty for a person, little for a script.
CONTACT_IP = Rule("contact-ip", "ip", 5, 60 * MINUTE)

# (method, path pattern, rules). First match wins; anything else under /api/
# still gets the API_IP safety net. Pages and /static aren't limited here —
# Cloudflare caches and shields those.
_ROUTES = [
    ("POST", re.compile(r"^/api/(daily/(guess|pour)|practice/new)$"), (DAILY_PLAYER, DAILY_IP, API_IP)),
    # Each callback with a code costs a call to the login site.
    ("GET", re.compile(r"^/sso/callback$"), (LOGIN_IP,)),
    ("GET", re.compile(r"^/api/account/export$"), (EXPORT_PLAYER, API_IP)),
    ("POST", re.compile(r"^/api/contact$"), (CONTACT_IP, API_IP)),
]


def rules_for(method: str, path: str) -> tuple[Rule, ...]:
    for m, pattern, rules in _ROUTES:
        if m == method and pattern.match(path):
            return rules
    if path.startswith("/api/"):
        return (API_IP,)
    return ()


def _now() -> float:
    return time.monotonic()


class _Buckets:
    """{(rule name, key): (tokens left, last update time)}, thread-safe —
    sync routes and this middleware run on different threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state: dict[tuple[str, str], tuple[float, float]] = {}
        self._ops = 0

    def _level(self, rule: Rule, key: str, now: float) -> float:
        tokens, last = self._state.get((rule.name, key), (rule.limit, now))
        return min(rule.limit, tokens + (now - last) * rule.limit / rule.period)

    def wait_time(self, rule: Rule, key: str) -> float:
        """Seconds until one token is available (0 = available now)."""
        now = _now()
        with self._lock:
            tokens = self._level(rule, key, now)
        return 0.0 if tokens >= 1 else (1 - tokens) * rule.period / rule.limit

    def spend(self, rule: Rule, key: str) -> None:
        now = _now()
        with self._lock:
            tokens = self._level(rule, key, now)
            self._state[(rule.name, key)] = (max(tokens - 1, 0.0), now)
            self._ops += 1
            if self._ops % 10_000 == 0:
                self._prune(now)

    def _prune(self, now: float) -> None:
        # A bucket idle for a full period has refilled completely, which is
        # the same as having no entry at all — drop it so memory stays bounded.
        rules = {r.name: r for _, _, rs in _ROUTES for r in rs} | {API_IP.name: API_IP}
        self._state = {
            k: v for k, v in self._state.items()
            if now - v[1] < rules[k[0]].period
        }

    def reset(self) -> None:
        with self._lock:
            self._state.clear()


buckets = _Buckets()

# Throttles the "would block" log line to one per bucket per minute, so a
# script hammering away produces a handful of lines, not thousands.
_last_logged: dict[tuple[str, str], float] = {}
_ip_source_logged = False


def client_ip(request) -> str:
    global _ip_source_logged
    real_ip = request.headers.get("x-real-ip", "").strip()
    if not _ip_source_logged:
        _ip_source_logged = True
        if real_ip:
            log.warning("rate limiting: client IPs come from Caddy's X-Real-IP header")
        else:
            log.warning(
                "rate limiting: no X-Real-IP header — using the connection address "
                "(fine locally; in production check the Caddyfile's header_up X-Real-IP)"
            )
    if real_ip:
        return real_ip
    return request.client.host if request.client else "unknown"


def _fingerprint(key: str) -> str:
    """Short stable hash, so logs can tell offenders apart without storing
    raw IPs or player ids."""
    return hashlib.sha256(key.encode()).hexdigest()[:10]


def _log_refusal(rule: Rule, key: str, path: str, wait: float) -> None:
    now = _now()
    if now - _last_logged.get((rule.name, key), -math.inf) < MINUTE:
        return
    _last_logged[(rule.name, key)] = now
    if len(_last_logged) > 10_000:
        _last_logged.clear()
    verb = "refused" if MODE == "enforce" else "would refuse (log-only mode)"
    log.warning(
        "rate limit %s: rule=%s %s=%s path=%s retry_after=%ds",
        verb, rule.name, rule.key, _fingerprint(key), path, math.ceil(wait),
    )


def _too_many(path: str, wait: float):
    seconds = max(1, math.ceil(wait))
    headers = {"Retry-After": str(seconds)}
    # `ok: false` + `reason` is the shape game.js already turns into a message.
    return JSONResponse(
        {"ok": False, "reason": f"Slow down a moment — try again in {seconds} s."},
        status_code=429, headers=headers,
    )


async def middleware(request, call_next):
    if MODE == "off":
        return await call_next(request)
    rules = rules_for(request.method, request.url.path)
    if not rules:
        return await call_next(request)

    path = request.url.path
    keys = {"ip": client_ip(request), "player": getattr(request.state, "player_id", None)}
    checks = [(rule, keys[rule.key]) for rule in rules if keys[rule.key]]

    blocked_wait = 0.0
    for rule, key in checks:
        wait = buckets.wait_time(rule, key)
        if wait > 0:
            _log_refusal(rule, key, path, wait)
            blocked_wait = max(blocked_wait, wait)
    if blocked_wait and MODE == "enforce":
        return _too_many(path, blocked_wait)

    for rule, key in checks:
        if rule.count_statuses is None:
            buckets.spend(rule, key)
    response = await call_next(request)
    for rule, key in checks:
        if rule.count_statuses and response.status_code in rule.count_statuses:
            buckets.spend(rule, key)
    return response
