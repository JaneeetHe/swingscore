# backend/database.py
"""Database engine, session factory and FastAPI dependency.

Dev uses SQLite (file on disk), production uses PostgreSQL.
Switch by setting the SWINGSCORE_DATABASE_URL environment variable, e.g.

    postgresql+psycopg://user:pass@host:5432/swingscore
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import create_engine, event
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

def init_db() -> None:
    """Create all tables if they do not exist. Safe to call repeatedly."""
    Base.metadata.create_all(bind=engine)


def drop_db() -> None:
    """Drop all tables. Development only."""
    Base.metadata.drop_all(bind=engine)


def get_db() -> Iterator[Session]:
    """FastAPI dependency:  db: Session = Depends(get_db)"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


if __name__ == "__main__":
    init_db()
    print(f"[ok] tables created at {DATABASE_URL}")