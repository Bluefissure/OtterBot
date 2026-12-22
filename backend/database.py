from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from backend.config import Settings


class Base(DeclarativeBase):
    """Shared metadata for application models and Alembic."""


def make_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        pool_timeout=1,
        connect_args={"connect_timeout": 2, "tcp_user_timeout": 3000},
    )


@contextmanager
def session_scope(engine: Engine) -> Generator[Session]:
    """Commit on success, roll back on error, and always close the session."""
    with Session(engine) as session, session.begin():
        yield session
