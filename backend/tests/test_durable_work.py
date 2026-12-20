"""Durable work claims, recovery and transaction fencing on isolated SQLite."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.database.base import Base
from app.models import Job, Upload, WorkItem
from app.services.durable_work import (
    LeaseLost, RetryableWorkError, claim_work, enqueue_work, execute_one,
    fenced_factory, finish_claim, reap_exhausted, renew_claim, retry_claim,
    DurableDispatcher,
)


original_dispatcher_start = DurableDispatcher.start


@pytest.fixture
def work_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'work.sqlite'}",
                              connect_args={"check_same_thread": False, "timeout": 10})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        upload = Upload(filename="fixture.mp4", content_type="video/mp4", size_bytes=1, storage_path="fixture")
        job = Job(upload=upload, status="queued")
        db.add(job)
        db.flush()
        enqueue_work(db, job.id, "preprocessing")
        db.commit()
        job_id = job.id
    yield factory, job_id
    engine.dispose()


def expire(factory, item_id):
    with factory() as db:
        db.execute(sa.update(WorkItem).where(WorkItem.id == item_id).values(
            lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=10)))
        db.commit()


def test_competing_claims_and_persistence(work_db):
    factory, job_id = work_db
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda i: claim_work(factory, f"worker-{i}"), range(8)))
    winners = [c for c in claims if c]
    assert len(winners) == 1 and winners[0].job_id == job_id
    with factory() as db:
        item = db.get(WorkItem, winners[0].item_id)
        assert item.status == "running" and item.attempt_count == 1


def test_renew_reclaim_and_fence_stale_commit(work_db):
    factory, job_id = work_db
    first = claim_work(factory, "first")
    assert renew_claim(factory, first)
    expire(factory, first.item_id)
    assert not renew_claim(factory, first)
    assert claim_work(factory, "second", job_id=job_id) is None
    with factory() as db:
        item = db.get(WorkItem, first.item_id)
        assert item.status == "queued" and item.attempt_count == 1
        assert item.error_details == "Worker lease expired before the attempt completed."
        item.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    second = claim_work(factory, "second")
    assert second.token != first.token
    with fenced_factory(factory, first)() as db:
        db.get(Job, job_id).error_message = "stale write"
        with pytest.raises(LeaseLost):
            db.commit()
        db.rollback()
    with factory() as db:
        assert db.get(Job, job_id).error_message is None
    with fenced_factory(factory, second)() as db:
        db.get(Job, job_id).error_message = "current write"
        db.commit()
    finish_claim(factory, second)
    with factory() as db:
        assert db.get(WorkItem, second.item_id).status == "completed"


def test_expired_final_attempt_marks_job_failed(work_db):
    factory, job_id = work_db
    with factory() as db:
        db.query(WorkItem).update({WorkItem.max_attempts: 2})
        db.commit()
    first = claim_work(factory, "first")
    expire(factory, first.item_id)
    assert claim_work(factory, "second", job_id=job_id) is None
    with factory() as db:
        db.query(WorkItem).filter_by(job_id=job_id).update({
            WorkItem.available_at: datetime.now(timezone.utc) - timedelta(seconds=1)
        })
        db.commit()
    second = claim_work(factory, "second")
    expire(factory, second.item_id)
    assert claim_work(factory, "third") is None
    reap_exhausted(factory)
    with factory() as db:
        item = db.get(WorkItem, second.item_id)
        assert item.status == "failed" and item.attempt_count == 2
        assert db.get(Job, job_id).status == "failed"


def test_safe_transient_failure_is_bounded_backed_off_and_then_completes(work_db, monkeypatch):
    factory, job_id = work_db
    calls = []

    def transient_once(target, fenced, settings):
        calls.append("transient")
        raise RetryableWorkError("temporary local worker contention")

    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", transient_once)
    assert execute_one(factory, Settings(), job_id=job_id, kind="preprocessing")
    with factory() as db:
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert item.status == "queued"
        assert item.attempt_count == 1 and item.max_attempts == 3
        assert item.error_details == "temporary local worker contention"
        available_at = item.available_at.replace(tzinfo=timezone.utc) if item.available_at.tzinfo is None else item.available_at
        assert available_at > datetime.now(timezone.utc)
        item.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    def complete(target, fenced, settings):
        calls.append("complete")
        with fenced() as db:
            db.get(Job, target).status = "completed"
            db.commit()

    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", complete)
    assert execute_one(factory, Settings(), job_id=job_id, kind="preprocessing")
    with factory() as db:
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert calls == ["transient", "complete"]
        assert item.status == "completed" and item.attempt_count == 2


def test_unclassified_failure_is_terminal_and_not_retried(work_db, monkeypatch):
    factory, job_id = work_db

    def permanent(target, fenced, settings):
        raise ValueError("invalid local input")

    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", permanent)
    assert execute_one(factory, Settings(), job_id=job_id, kind="preprocessing")
    with factory() as db:
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert item.status == "failed" and item.attempt_count == 1
        assert item.error_details == "invalid local input"
        enqueue_work(db, job_id, "preprocessing", retry=True)
        retried = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert retried.attempt_count == 1
        db.rollback()


def test_safe_transient_failure_at_attempt_limit_becomes_terminal(work_db, monkeypatch):
    factory, job_id = work_db
    with factory() as db:
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        item.max_attempts = 1
        db.commit()

    def transient(target, fenced, settings):
        raise RetryableWorkError("temporary contention")

    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", transient)
    assert execute_one(factory, Settings(), job_id=job_id, kind="preprocessing")
    with factory() as db:
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert item.status == "failed" and item.attempt_count == item.max_attempts == 1
        assert item.error_details == "temporary contention"


def test_retry_backoff_is_exponential_and_capped():
    from app.services.durable_work import _backoff
    assert [_backoff(n) for n in (1, 2, 3, 4, 5, 100)] == [5, 10, 20, 40, 60, 60]


def test_explicit_retry_preserves_attempt_history_and_cannot_exceed_limit(work_db):
    from fastapi import HTTPException

    factory, job_id = work_db
    first = claim_work(factory, "first", job_id=job_id)
    finish_claim(factory, first, error="first attempt failed")
    with factory() as db:
        enqueue_work(db, job_id, "preprocessing", retry=True)
        item = db.query(WorkItem).filter_by(job_id=job_id, kind="preprocessing").one()
        assert item.attempt_count == 1
        assert item.error_details == "first attempt failed"
        available_at = item.available_at.replace(tzinfo=timezone.utc) if item.available_at.tzinfo is None else item.available_at
        assert available_at > datetime.now(timezone.utc)
        item.status = "failed"
        item.attempt_count = item.max_attempts
        db.commit()

    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            enqueue_work(db, job_id, "preprocessing", retry=True)
        assert exc.value.status_code == 409
        db.rollback()


def test_stale_worker_cannot_schedule_retry_after_reclaim(work_db):
    factory, job_id = work_db
    first = claim_work(factory, "first", job_id=job_id)
    expire(factory, first.item_id)
    assert claim_work(factory, "second", job_id=job_id) is None
    with factory() as db:
        db.query(WorkItem).filter_by(job_id=job_id).update({
            WorkItem.available_at: datetime.now(timezone.utc) - timedelta(seconds=1)
        })
        db.commit()
    second = claim_work(factory, "second", job_id=job_id)
    with pytest.raises(LeaseLost):
        retry_claim(factory, first, "stale transient failure")
    finish_claim(factory, second)
    with factory() as db:
        item = db.get(WorkItem, second.item_id)
        assert item.status == "completed" and item.attempt_count == 2


def test_restart_recovers_interrupted_preprocessing(work_db, monkeypatch):
    factory, job_id = work_db
    first = claim_work(factory, "interrupted")
    with fenced_factory(factory, first)() as db:
        db.get(Job, job_id).status = "sampling_frames"
        db.commit()
    expire(factory, first.item_id)
    assert claim_work(factory, "recovery-scheduler", job_id=job_id) is None
    # The lease recovery delay is persisted; advance only this isolated test row.
    with factory() as db:
        db.query(WorkItem).filter_by(job_id=job_id).update({
            WorkItem.available_at: datetime.now(timezone.utc) - timedelta(seconds=1)
        })
        db.commit()
    def complete(target, fenced, settings):
        with fenced() as db:
            job = db.get(Job, target)
            assert job.status == "queued"
            job.status = "completed"
            db.commit()
    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", complete)
    assert execute_one(factory, Settings(), worker_id="replacement")
    with factory() as db:
        assert db.get(Job, job_id).status == "completed"
        assert db.get(WorkItem, first.item_id).status == "completed"
        assert db.get(WorkItem, first.item_id).attempt_count == 2


def test_duplicate_enqueue_rejected(work_db):
    factory, job_id = work_db
    from fastapi import HTTPException
    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            enqueue_work(db, job_id, "preprocessing")
        assert exc.value.status_code == 409
        db.rollback()


def test_postgresql_claim_compiles_with_skip_locked():
    statements = []
    class Result:
        def all(self):
            return []
        def first(self):
            return None
    class FakeSession:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get_bind(self): return SimpleNamespace(dialect=postgresql.dialect())
        def execute(self, statement):
            statements.append(statement)
            return Result()
        def commit(self): pass
    assert claim_work(FakeSession, "worker") is None
    sql = str(statements[-1].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in sql and "clock_timestamp()" in sql


def test_failed_notification_leaves_work_discoverable(work_db):
    from app.services.durable_work import notify_work
    factory, job_id = work_db
    class BrokenNotifier:
        def submit(self, *args):
            raise RuntimeError("notification unavailable")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        executor=BrokenNotifier(), session_factory=factory, settings=Settings())))
    notify_work(request, job_id, "preprocessing")
    assert claim_work(factory, "replacement", job_id=job_id).job_id == job_id


def test_dispatcher_can_resume_persisted_work(work_db, monkeypatch):
    import threading
    from app.services.durable_work import DurableDispatcher
    factory, job_id = work_db
    finished = threading.Event()
    def complete(target, fenced, settings):
        with fenced() as db:
            db.get(Job, target).status = "completed"
            db.commit()
        finished.set()
    monkeypatch.setattr("app.workers.preprocessing.run_preprocessing", complete)
    dispatcher = DurableDispatcher(factory, Settings(durable_worker_count=1))
    # Exercise the real polling lifecycle despite the deterministic API fixture.
    original_dispatcher_start(dispatcher)
    try:
        assert finished.wait(5)
    finally:
        dispatcher.shutdown()
    with factory() as db:
        assert db.query(WorkItem).filter_by(job_id=job_id).one().status == "completed"
