from alembic import context

from backend import (  # Register mapped tables.
    adoption, catalog, fate_groups, fate_store, gallery, game_quest, game_version, game_weather, identity,
    mcp_registry, push_guard, push_jobs, relay_store, relay_worker, web_session,
)
from backend.config import Settings
from backend.database import Base, make_engine


def run_migrations_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(Settings())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
