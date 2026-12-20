"""Database foundation tests. All database connections are temporary SQLite."""
import configparser
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.core.config import Settings
from app.database.base import Base
from app.database import session
from app.main import create_app
import app.models  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
REVISION = BACKEND / "migrations" / "versions" / "0001_initial.py"


def test_database_urls_and_pool_options(monkeypatch, tmp_path):
    assert session.database_url_for_engine("postgres://localhost/test").drivername == "postgresql+psycopg"
    assert session.database_url_for_engine("postgresql://localhost/test").drivername == "postgresql+psycopg"
    assert session.database_url_for_engine("postgresql+psycopg://localhost/test").drivername == "postgresql+psycopg"
    assert session.database_url_for_engine("sqlite:///example.db").drivername == "sqlite"
    captured = {}
    def fake_engine(url, **kwargs):
        captured.update(url=url, **kwargs)
        return object()
    monkeypatch.setattr(session, "create_engine", fake_engine)
    monkeypatch.setattr(session, "sessionmaker", lambda **kwargs: object())
    session.create_database("postgresql://localhost/test", pool_size=3, max_overflow=1, pool_timeout=8)
    assert captured["pool_pre_ping"] is True
    assert (captured["pool_size"], captured["max_overflow"], captured["pool_timeout"]) == (3, 1, 8)
    with pytest.raises(ValueError):
        session.create_database("postgresql://localhost/test", pool_size=0)
    captured.clear()
    session.create_database(f"sqlite:///{tmp_path / 'test.sqlite'}")
    assert captured["connect_args"] == {"check_same_thread": False}
    assert "pool_size" not in captured


def test_production_rejects_incomplete_schema_without_creating_tables(tmp_path):
    app = create_app(Settings(environment="production", database_url=f"sqlite:///{tmp_path / 'empty.sqlite'}"))
    try:
        with pytest.raises(RuntimeError, match="Database schema is incomplete"):
            with TestClient(app):
                pass
        assert sa.inspect(app.state.engine).get_table_names() == []
    finally:
        app.state.engine.dispose()


def test_production_accepts_complete_schema(tmp_path):
    app = create_app(Settings(environment="production", database_url=f"sqlite:///{tmp_path / 'complete.sqlite'}"))
    try:
        Base.metadata.create_all(app.state.engine)
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
    finally:
        app.state.engine.dispose()


def test_alembic_configuration_discovers_frozen_revision():
    config = configparser.ConfigParser()
    config.read(BACKEND / "alembic.ini")
    assert config.get("alembic", "script_location", raw=True).endswith("/migrations")
    assert REVISION.is_file()
    assert (BACKEND / "migrations" / "env.py").is_file()
    assert (BACKEND / "migrations" / "script.py.mako").is_file()


def test_frozen_baseline_matches_metadata_on_sqlite(monkeypatch, tmp_path):
    # Exercise the revision's table declarations without requiring Alembic.
    # The real Alembic runner is tested separately when installed.
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'baseline.sqlite'}")
    with engine.begin() as connection:
        metadata = sa.MetaData()
        class Operations:
            def get_bind(self):
                return connection
            def create_table(self, name, *items):
                sa.Table(name, metadata, *items).create(connection)
            def create_index(self, name, table, columns, unique=False):
                sa.Index(name, *(metadata.tables[table].c[c] for c in columns),
                         unique=unique).create(connection)
        module = ModuleType("alembic")
        module.op = Operations()
        module.context = SimpleNamespace(is_offline_mode=lambda: False)
        monkeypatch.setitem(sys.modules, "alembic", module)
        revision = runpy.run_path(str(REVISION))
        revision["upgrade"]()
        with pytest.raises(RuntimeError, match="empty application schema"):
            revision["upgrade"]()
        inspector = sa.inspect(connection)
        assert set(inspector.get_table_names()) == set(Base.metadata.tables) - {"work_items"}
        for name, table in Base.metadata.tables.items():
            if name == "work_items":
                continue
            assert {c["name"]: c["nullable"] for c in inspector.get_columns(name)} == {
                c.name: c.nullable for c in table.columns}
            actual_fk = {(tuple(f["constrained_columns"]), f["referred_table"],
                          tuple(f["referred_columns"]), f.get("options", {}).get("ondelete"))
                         for f in inspector.get_foreign_keys(name)}
            expected_fk = {(tuple(c.name for c in f.columns), f.elements[0].column.table.name,
                            tuple(e.column.name for e in f.elements), f.ondelete)
                           for f in table.foreign_key_constraints}
            assert actual_fk == expected_fk
            assert {tuple(c["column_names"]) for c in inspector.get_unique_constraints(name)} == {
                tuple(c.name for c in constraint.columns) for constraint in table.constraints
                if isinstance(constraint, sa.UniqueConstraint)}
            assert {(i["name"], i["unique"]) for i in inspector.get_indexes(name)} == {
                (i.name, i.unique) for i in table.indexes}
    engine.dispose()


def test_postgresql_ddl_compiles_without_a_server():
    for table in Base.metadata.sorted_tables:
        assert str(sa.schema.CreateTable(table).compile(dialect=postgresql.dialect()))


def test_real_alembic_upgrade_when_available(monkeypatch, tmp_path):
    pytest.importorskip("alembic", reason="Alembic is not installed in the existing environment")
    from alembic import command
    from alembic.config import Config
    path = tmp_path / "alembic.sqlite"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
    config = Config(str(BACKEND / "alembic.ini"))
    command.upgrade(config, "head")
    engine = sa.create_engine(f"sqlite:///{path}")
    try:
        assert set(Base.metadata.tables).issubset(sa.inspect(engine).get_table_names())
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0002_work_items"
    finally:
        engine.dispose()
