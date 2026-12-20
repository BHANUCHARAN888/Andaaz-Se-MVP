"""Alembic uses only the explicitly supplied DATABASE_URL."""
import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.database.base import Base
from app.database.session import database_url_for_engine
import app.models  # noqa: F401

target_metadata = Base.metadata


def run_migrations():
    value = os.environ.get("DATABASE_URL")
    if not value:
        raise RuntimeError("Set DATABASE_URL explicitly before running Alembic.")
    url = database_url_for_engine(value)
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=target_metadata, literal_binds=True,
                          dialect_opts={"paramstyle": "named"})
        with context.begin_transaction():
            context.run_migrations()
    else:
        engine = create_engine(url, poolclass=NullPool, pool_pre_ping=True)
        try:
            with engine.connect() as connection:
                context.configure(connection=connection, target_metadata=target_metadata)
                with context.begin_transaction():
                    context.run_migrations()
        finally:
            engine.dispose()


run_migrations()
