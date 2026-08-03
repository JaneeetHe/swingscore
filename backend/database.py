"""
Database engine, session factory and the FastAPI session dependency.

This module holds no table definitions — those live in models.py, which imports
Base from here. Keeping them separate avoids a circular import between
models.py and main.py.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from config import DATABASE_URL

# check_same_thread=False is required because the background pipeline task runs
# in a different thread from the request that created the session.
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """FastAPI dependency: yields a session and always closes it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Create all tables. Safe to call repeatedly."""
    import models  # noqa: F401 — registers models on Base.metadata

    Base.metadata.create_all(bind=engine)