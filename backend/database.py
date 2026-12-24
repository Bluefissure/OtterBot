from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from backend.config import Settings


class Base(DeclarativeBase):
    """Shared metadata for application models and Alembic."""


def make_engine(settings: Settings, *, web: bool = False) -> Engine:
    connect_args: dict[str, int | str] = {"connect_timeout": 2, "tcp_user_timeout": 3000}
    if not web:
        return create_engine(settings.database_url, pool_timeout=1, connect_args=connect_args)

    # Only bound interactive work. Imports, migrations and relay locks have different budgets.
    from backend.web_metrics import WebPool, track_sql

    connect_args["options"] = "-c statement_timeout=5000 -c lock_timeout=1000"
    engine = create_engine(
        settings.database_url, poolclass=WebPool, pool_size=5, max_overflow=5,
        pool_timeout=1, connect_args=connect_args,
    )
    track_sql(engine)
    return engine


@contextmanager
def session_scope(engine: Engine) -> Generator[Session]:
    """Commit on success, roll back on error, and always close the session."""
    with Session(engine) as session, session.begin():
        yield session
