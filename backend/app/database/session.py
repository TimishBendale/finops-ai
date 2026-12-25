"""Session factory and request-scoped session dependency."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session, sessionmaker

from backend.app.database.connection import get_engine

SessionFactory = sessionmaker(expire_on_commit=False)


def new_session() -> Session:
    """Open a session on the process-wide engine."""
    return SessionFactory(bind=get_engine())


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, rolled back on any error."""
    session = new_session()
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
