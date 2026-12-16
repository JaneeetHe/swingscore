# backend/database.py
"""Database engine, session factory, schema migration and FastAPI dependency.

SQLite everywhere today: a file under the data directory (on Railway, the
/data volume). SWINGSCORE_DATABASE_URL overrides it, e.g.

    postgresql+psycopg://user:pass@host:5432/swingscore

The schema is owned by Alembic (backend/migrations), not by create_all:
create_all only creates missing tables and cannot change an existing one, and
the production database holds user data (DEVLOG design gap 6).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import config
from models import Base  # use `from .models import Base` once running as a package

# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

# config.SQLITE_PATH is backend/swingscore.db locally, or
# $SWINGSCORE_DATA_DIR/swingscore.db when that variable is set.
DEFAULT_SQLITE_PATH = config.SQLITE_PATH

DATABASE_URL = os.getenv(
    "SWINGSCORE_DATABASE_URL",
    f"sqlite:///{DEFAULT_SQLITE_PATH}",
)

_is_sqlite = DATABASE_URL.startswith("sqlite")

engine: Engine = create_engine(
    DATABASE_URL,
    # SQLite blocks cross-thread connections by default; FastAPI's threadpool
    # and background tasks run handlers off the main thread.
    connect_args={"check_same_thread": False} if _is_sqlite else {},
    pool_pre_ping=not _is_sqlite,
    echo=bool(os.getenv("SWINGSCORE_SQL_ECHO")),
)


@event.listens_for(Engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    """Enable WAL + foreign keys on SQLite.

    WAL matters here: the analysis worker writes progress updates while the
    frontend polls /api/task/{id}, so readers must not block on the writer.
    """
    if not _is_sqlite:
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,  # objects stay usable after commit (background tasks)
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

BACKEND_DIR = Path(__file__).resolve().parent

# The revision that describes the schema every pre-Alembic database was built
# with. A database with our tables but no alembic_version row is adopted at
# this revision, never re-created.
BASELINE_REVISION = "0001"


def _alembic_config(connection):
    """Alembic config bound to an already-open connection."""
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    # Absolute, so it works whatever the working directory is.
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.attributes["connection"] = connection
    return cfg


def _sqlite_schema(connection) -> list[tuple[str, str, str]]:
    """Every table and index definition, whitespace-normalised."""
    rows = connection.exec_driver_sql(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version' "
        "ORDER BY type, name"
    ).fetchall()
    return [(kind, name, " ".join((sql or "").split()))
            for kind, name, sql in rows]


def _baseline_sqlite_schema() -> list[tuple[str, str, str]]:
    """The schema BASELINE_REVISION produces, built in a scratch database."""
    from alembic import command

    scratch = create_engine("sqlite://")
    try:
        with scratch.connect() as connection:
            command.upgrade(_alembic_config(connection), BASELINE_REVISION)
            return _sqlite_schema(connection)
    finally:
        scratch.dispose()


def _adopt_legacy_database(connection, cfg) -> None:
    """
    Stamp a create_all-built database as BASELINE_REVISION, without touching
    its tables, but ONLY if its schema is exactly the baseline's.

    A mismatch stops the application instead of stamping. Stamping a database
    whose schema differs would record it as up to date while it is not, and
    every later migration would then run against the wrong starting point -
    the silent failure this check exists to prevent. Refusing to start is loud
    and touches no data.
    """
    from alembic import command

    if connection.dialect.name != "sqlite":
        raise RuntimeError(
            "This database has SwingScore tables but no Alembic version, and "
            "automatic adoption is only implemented for SQLite. Check its "
            f"schema against migrations revision {BASELINE_REVISION}, then run "
            f"`alembic stamp {BASELINE_REVISION}` from backend/."
        )
    found = _sqlite_schema(connection)
    expected = _baseline_sqlite_schema()
    if found != expected:
        missing = [item[:2] for item in expected if item not in found]
        extra = [item[:2] for item in found if item not in expected]
        raise RuntimeError(
            "Refusing to adopt an un-versioned database whose schema differs "
            f"from migrations revision {BASELINE_REVISION}. Differs in: "
            f"expected-but-not-found {missing}, found-but-not-expected "
            f"{extra}. No data was changed."
        )
    command.stamp(cfg, BASELINE_REVISION)
    print(f"[db] adopted existing database at revision {BASELINE_REVISION}")


def init_db() -> None:
    """
    Bring the schema to the latest migration. Safe to call on every start.

      empty database          runs every migration from the baseline
      versioned database      runs only the migrations it has not had
      pre-Alembic database    adopted at the baseline (see
                              _adopt_legacy_database), then upgraded
    """
    from alembic import command

    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        cfg = _alembic_config(connection)
        if ("alembic_version" not in tables
                and tables & set(Base.metadata.tables)):
            _adopt_legacy_database(connection, cfg)
        command.upgrade(cfg, "head")
        connection.commit()


def drop_db() -> None:
    """Drop all tables, including Alembic's version table. Development only."""
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")


def get_db() -> Iterator[Session]:
    """FastAPI dependency:  db: Session = Depends(get_db)"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


if __name__ == "__main__":
    init_db()
    print(f"[ok] schema at the latest migration: {DATABASE_URL}")