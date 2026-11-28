"""Alembic's entry point: connects to the app's database (database.engine)
and compares against the app's models (models.py, via SQLModel.metadata).

render_as_batch: SQLite (local runs, tests) can't ALTER most things in place,
so Alembic rebuilds the table instead; on Postgres it's a no-op wrapper."""

from alembic import context
from sqlmodel import SQLModel

import models  # noqa: F401 — registers the tables on SQLModel.metadata
from database import engine

target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    """`alembic upgrade head --sql`: print the SQL instead of running it."""
    context.configure(
        url=str(engine.url),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        render_as_batch=engine.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:  # handed over by migrate.py
        _run(connection)
        return
    with engine.connect() as connection:
        _run(connection)


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
