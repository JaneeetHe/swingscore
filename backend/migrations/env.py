"""
Alembic environment for SwingScore.

Two ways in:

  * database.init_db() at application startup passes its own open connection
    in config.attributes["connection"].
  * The alembic CLI (run from backend/) gets the engine from database.py, so
    it honours SWINGSCORE_DATABASE_URL and SWINGSCORE_DATA_DIR exactly as the
    app does.

SQLITE AND FOREIGN KEYS. SQLite cannot ALTER most things, so migrations run
in batch mode: create a new table, copy the rows, drop the old one, rename.
database.py turns PRAGMA foreign_keys ON for every connection, and
swings.task_id is ON DELETE CASCADE, so dropping the old `tasks` table during
a batch rebuild would delete every swing. Foreign keys are therefore switched
OFF for the duration of the migration and checked with foreign_key_check
before being switched back on. The PRAGMA is a no-op inside a transaction, so
it is issued before the migration transaction begins.
"""

from alembic import context

import database
from models import Base

target_metadata = Base.metadata


def _configure(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite ALTER support is minimal; batch mode rebuilds the table.
        render_as_batch=True,
        compare_type=True,
    )


def _run(connection) -> None:
    is_sqlite = connection.dialect.name == "sqlite"
    if is_sqlite:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
        if is_sqlite:
            problems = connection.exec_driver_sql(
                "PRAGMA foreign_key_check"
            ).fetchall()
            if problems:
                raise RuntimeError(
                    f"migration left {len(problems)} foreign-key violation(s): "
                    f"{problems[:5]}"
                )
    finally:
        if is_sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def run_migrations_offline() -> None:
    context.configure(
        url=database.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    with database.engine.connect() as connection:
        _run(connection)
        connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
