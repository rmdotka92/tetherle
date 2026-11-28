"""Bring the database schema up to date: `python migrate.py`.

entrypoint.sh runs this once per deploy, before the uvicorn workers start; it
is the only thing that changes the schema. Under the hood it's
`alembic upgrade head` (migrations/versions/), plus a Postgres lock around the
whole run, so two app instances deploying at once can't migrate concurrently:
the second waits, then finds nothing left to do.

The run is one transaction: on Postgres, a migration that fails halfway
leaves the schema exactly as it was.

After changing models.py, write the next migration with

    alembic revision --autogenerate -m "what changed"

and read it before committing (autogenerate misses renames).
"""

import logging
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlmodel import SQLModel

import models  # noqa: F401 — registers the tables on SQLModel.metadata
import observability
from database import engine

ALEMBIC_INI = Path(__file__).parent / "alembic.ini"
# Any fixed number; only has to be the same for every instance.
_LOCK_KEY = 732_002

log = logging.getLogger("migrate")


def alembic_config(connection=None) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    if connection is not None:
        cfg.attributes["connection"] = connection  # picked up by migrations/env.py
    return cfg


def schema_differences(connection) -> list:
    """What Alembic would change to make the database match models.py
    (empty = they match)."""
    ctx = MigrationContext.configure(connection, opts={"compare_type": True})
    return compare_metadata(ctx, SQLModel.metadata)


def current_revision(connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def migrate() -> None:
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Released automatically when this transaction ends.
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
        command.upgrade(alembic_config(connection), "head")
        log.info("database schema is up to date (revision %s)", current_revision(connection))


if __name__ == "__main__":
    observability.setup_logging()
    migrate()
