"""SQLAlchemy engine and request-scoped session dependency."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker


def database_url_for_engine(database_url: str) -> URL:
    """Use Psycopg 3 for unqualified PostgreSQL URLs, including postgres://."""
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    return url


def create_database(
    database_url: str, *, pool_size: int = 5, max_overflow: int = 2,
    pool_timeout: float = 30.0,
) -> tuple[Engine, sessionmaker[Session]]:
    url = database_url_for_engine(database_url)
    options = {"pool_pre_ping": True}
    if url.get_backend_name() == "sqlite":
        options["connect_args"] = {"check_same_thread": False}
    elif url.get_backend_name() == "postgresql":
        if pool_size < 1 or max_overflow < 0 or pool_timeout <= 0:
            raise ValueError("PostgreSQL pool size and timeout must be positive and overflow nonnegative")
        options.update(pool_size=pool_size, max_overflow=max_overflow, pool_timeout=pool_timeout)
    engine = create_engine(url, **options)
    return engine, sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session(request: Request) -> Generator[Session, None, None]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session
