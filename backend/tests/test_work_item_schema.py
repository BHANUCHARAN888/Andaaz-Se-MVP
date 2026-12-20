"""Isolated migration and ORM checks for durable work item state."""
from pathlib import Path

import sqlalchemy as sa
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from app.models import Job, Upload, WorkItem

BACKEND = Path(__file__).resolve().parents[1]


def test_work_item_migration_and_downgrade_preserve_existing_rows(tmp_path, monkeypatch):
    path = tmp_path / "work-items.sqlite"
    url = f"sqlite:///{path}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(BACKEND / "alembic.ini"))
    command.upgrade(config, "0001_initial")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("INSERT INTO guests (display_name) VALUES ('fixture')"))
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        inspector = sa.inspect(engine)
        assert "work_items" in inspector.get_table_names()
        assert {c["name"] for c in inspector.get_columns("work_items")} == {
            "id", "job_id", "kind", "status", "worker_id", "claim_token",
            "lease_expires_at", "attempt_count", "max_attempts", "available_at",
            "error_details", "created_at", "updated_at", "completed_at",
        }
        assert {i["name"] for i in inspector.get_indexes("work_items")} == {
            "ix_work_items_queue", "ix_work_items_lease",
        }
        assert inspector.get_foreign_keys("work_items")[0]["options"]["ondelete"] == "CASCADE"
        assert inspector.get_unique_constraints("work_items")[0]["column_names"] == ["job_id", "kind"]
        assert {c["name"] for c in inspector.get_check_constraints("work_items")} == {
            "ck_work_items_kind", "ck_work_items_status", "ck_work_items_attempts",
        }
        command.downgrade(config, "0001_initial")
        assert "work_items" not in sa.inspect(engine).get_table_names()
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT count(*) FROM guests")) == 1
            assert connection.scalar(sa.text("PRAGMA integrity_check")) == "ok"
    finally:
        engine.dispose()


def test_work_item_orm_defaults_and_constraints(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'orm.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")
    engine = sa.create_engine(url)
    try:
        with Session(engine) as session:
            upload = Upload(filename="fixture.mp4", content_type="video/mp4", size_bytes=10, storage_path="fixture")
            job = Job(upload=upload)
            item = WorkItem(job=job, kind="pipeline")
            session.add(item)
            session.commit()
            assert item.id and item.status == "queued"
            assert (item.attempt_count, item.max_attempts) == (0, 3)
            assert item.available_at is not None
            session.add(WorkItem(job_id=job.id, kind="pipeline"))
            with pytest.raises(sa.exc.IntegrityError):
                session.commit()
            session.rollback()
            session.add(WorkItem(job_id=job.id, kind="pipeline", attempt_count=4, max_attempts=3))
            with pytest.raises(sa.exc.IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
