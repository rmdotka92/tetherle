"""The database connection pool and the one-session-per-request rule.

Pool. Opening a Postgres connection is slow (a few ms, plus memory on the
database side), so each worker keeps a pool of open connections and lends one
to whatever needs the database. The numbers are explicit (they used to be
SQLAlchemy's defaults) and can be overridden from .env:

  DB_POOL_SIZE     connections kept open per worker              (10)
  DB_MAX_OVERFLOW  extra ones opened for a busy moment, then
                   closed again                                   (5)
  DB_POOL_TIMEOUT  seconds a request waits for a free connection
                   before giving up with "busy, try again"
                   (app.py's pool_exhausted handler)              (10)

pool_pre_ping tests each connection with a tiny query before lending it, so
connections left dead by a Postgres restart are replaced quietly instead of
failing a player's request; pool_recycle retires connections after 30 min.

Budget: every worker of every app instance can hold POOL_SIZE + MAX_OVERFLOW
connections, and they must all fit under Postgres's max_connections (100 by
default) with room left for backups and admin tools. check_connection_budget()
logs the arithmetic at startup and raises an error-level line (→ Sentry) when
it doesn't fit.

Sessions. Routes don't open their own sessions: they declare a `session:
SessionDep` parameter and FastAPI hands them one per request (get_session),
closed as soon as the route returns. Helpers take that session as an
argument. One session can hold at most one connection, so no request can
ever hold two — which is what makes the pool safe under load: a request
holding one connection while waiting for a second can, when every request
does it at once, leave all of them waiting on each other forever.
The session only takes a connection on its first query, so a route that
never touches the database costs nothing.
"""

import logging
import os
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from sqlalchemy import text
from sqlmodel import Session, create_engine

import models  # noqa: F401 — imported so SQLModel sees the table definitions

load_dotenv()

log = logging.getLogger("database")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///fallback.db")
POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "10"))
MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "5"))
POOL_TIMEOUT = float(os.getenv("DB_POOL_TIMEOUT", "10"))
# Connections kept free for things other than the app: the nightly backup,
# migrate.py, an admin's psql session.
RESERVED_CONNECTIONS = 10


def make_engine(url: str):
    if url.startswith("sqlite"):
        # Local runs and tests: SQLite has no server, so no pool to tune.
        return create_engine(url, echo=False)
    return create_engine(
        url,
        echo=False,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT,
        pool_pre_ping=True,
        pool_recycle=1800,
    )


engine = make_engine(DATABASE_URL)

# The schema itself is managed by Alembic (migrations/), applied by
# `python migrate.py` before the app starts — the app never changes it.


def get_session():
    with Session(engine) as session:
        yield session


# scope="function": the session closes (handing its connection back) as soon
# as the route returns, not after the response has been sent to the player.
SessionDep = Annotated[Session, Depends(get_session, scope="function")]


def release(session: Session) -> None:
    """Hand the session's connection back to the pool before something slow
    that doesn't need the database (e.g. an outside API call). Rows already
    loaded stay readable; the session reconnects if it's used again."""
    session.close()


def check_connection_budget(workers: int, instances: int = 1, limit: int | None = None) -> bool:
    """Log whether every worker's pool fits in Postgres's max_connections
    (`limit`, read from the database when not given). Called once at startup
    (app.lifespan). Returns whether it fits."""
    if limit is None:
        if engine.dialect.name != "postgresql":
            return True
        try:
            with engine.connect() as conn:
                limit = int(conn.execute(text("SHOW max_connections")).scalar())
        except Exception as exc:  # the app still starts; /healthz reports the DB
            log.warning("connection budget: couldn't read max_connections: %s", exc)
            return True
    per_worker = POOL_SIZE + MAX_OVERFLOW
    needed = per_worker * workers * instances
    fields = {"per_worker": per_worker, "workers": workers, "instances": instances,
              "needed": needed, "max_connections": limit,
              "reserved": RESERVED_CONNECTIONS}
    if needed + RESERVED_CONNECTIONS > limit:
        log.error(
            "connection budget exceeded: %d instance(s) x %d workers x %d connections "
            "= %d, but Postgres allows %d (keeping %d spare). Lower DB_POOL_SIZE / "
            "DB_MAX_OVERFLOW or WEB_CONCURRENCY, or raise max_connections.",
            instances, workers, per_worker, needed, limit, RESERVED_CONNECTIONS,
            extra=fields,
        )
        return False
    log.info(
        "connection budget: %d instance(s) x %d workers x %d connections = %d of %d",
        instances, workers, per_worker, needed, limit, extra=fields,
    )
    return True
