"""Database-backed work claims and transaction-fenced worker sessions."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import threading
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, event, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import Job, PipelineRun, RecipeGeneration, Transcript, VisualAnalysis, WorkItem
from app.services.errors import public_error

log = logging.getLogger(__name__)
LEASE_SECONDS = 120
POLL_SECONDS = 1.0
MAX_WORKERS = 2
# Keep in sync with WorkItem.max_attempts' model/server default. Attempts are
# counted on successful claims, so the initial run is attempt one.
MAX_ATTEMPTS = 3
RETRY_BASE_SECONDS = 5
RETRY_MAX_SECONDS = 60


class LeaseLost(RuntimeError):
    pass


class RetryableWorkError(RuntimeError):
    """A failure a worker has explicitly determined is safe to retry.

    Provider timeouts and errors with an ambiguous remote outcome must not use
    this exception: retrying those could repeat a billable or non-idempotent
    request. Unclassified errors remain terminal.
    """


@dataclass(frozen=True)
class Claim:
    item_id: str
    job_id: str
    kind: str
    worker_id: str
    token: str


def enqueue_work(db: Session, job_id: str, kind: str, *, retry: bool = False) -> None:
    """Call before committing the associated API state change."""
    # Serialize competing requests for different kinds on the same job.
    db.execute(update(Job).where(Job.id == job_id).values(updated_at=Job.updated_at))
    active = set(db.scalars(select(WorkItem.kind).where(
        WorkItem.job_id == job_id, WorkItem.status.in_(("queued", "running"))
    )))
    # Standalone speech and vision can run independently after preprocessing.
    independent = {"transcription", "visual_analysis"}
    if active and not (kind in independent and active <= independent - {kind}):
        raise HTTPException(409, "Work is already active for this job")
    item = db.scalar(select(WorkItem).where(WorkItem.job_id == job_id, WorkItem.kind == kind))
    if item is None:
        db.add(WorkItem(job_id=job_id, kind=kind, max_attempts=MAX_ATTEMPTS))
    elif retry and item.status == "failed":
        if item.attempt_count >= item.max_attempts:
            raise HTTPException(409, "Maximum work attempts reached; this job cannot be retried again")
        item.status = "queued"
        item.worker_id = item.claim_token = item.lease_expires_at = None
        # Retain the previous failure until another attempt replaces it.
        item.completed_at = None
        item.available_at = datetime.now(timezone.utc) + timedelta(seconds=_backoff(item.attempt_count))
    else:
        raise HTTPException(409, "Work already exists for this job")


def _dialect(db):
    return db.get_bind().dialect.name


def _future(dialect, seconds):
    seconds = int(seconds)
    if dialect == "sqlite":
        return func.datetime("now", f"+{seconds} seconds")
    if dialect == "postgresql":
        from sqlalchemy import text
        return func.clock_timestamp() + text(f"INTERVAL '{seconds} seconds'")
    raise ValueError("Durable work supports SQLite and PostgreSQL")


def _backoff(attempt_count):
    """Capped exponential delay after a failed claimed attempt."""
    exponent = max(0, int(attempt_count) - 1)
    # Avoid constructing enormous integers if an operator ever configures a
    # much higher attempt budget; five doubles already exceed the 60-second cap.
    return min(RETRY_BASE_SECONDS * (2 ** min(exponent, 5)), RETRY_MAX_SECONDS)


def _due(column, dialect, *, future=False):
    if dialect == "sqlite":
        return func.julianday(column) > func.julianday("now") if future else func.julianday(column) <= func.julianday("now")
    if dialect == "postgresql":
        return column > func.clock_timestamp() if future else column <= func.clock_timestamp()
    raise ValueError("Durable work supports SQLite and PostgreSQL")


def _owned(claim, dialect):
    return and_(WorkItem.id == claim.item_id, WorkItem.status == "running",
                WorkItem.worker_id == claim.worker_id, WorkItem.claim_token == claim.token,
                WorkItem.lease_expires_at.is_not(None), _due(WorkItem.lease_expires_at, dialect, future=True))


def claim_work(factory, worker_id, *, job_id=None, kind=None, lease_seconds=LEASE_SECONDS):
    if lease_seconds < 2:
        raise ValueError("Lease must be at least two seconds")
    with factory() as db:
        dialect = _dialect(db)
        # Turn abandoned non-final leases into delayed queue entries. A worker
        # crash therefore consumes the claimed attempt and follows the same
        # capped backoff as an explicitly classified transient failure.
        expired = db.execute(select(WorkItem.id, WorkItem.attempt_count).where(
            WorkItem.status == "running", WorkItem.lease_expires_at.is_not(None),
            _due(WorkItem.lease_expires_at, dialect),
            WorkItem.attempt_count < WorkItem.max_attempts,
        )).all()
        for item_id, attempts in expired:
            db.execute(update(WorkItem).where(
                WorkItem.id == item_id, WorkItem.status == "running",
                WorkItem.lease_expires_at.is_not(None), _due(WorkItem.lease_expires_at, dialect),
                WorkItem.attempt_count == attempts, WorkItem.attempt_count < WorkItem.max_attempts,
            ).values(status="queued", worker_id=None, claim_token=None, lease_expires_at=None,
                     error_details="Worker lease expired before the attempt completed.",
                     available_at=_future(dialect, _backoff(attempts))))
        if expired:
            db.commit()
        eligible = and_(WorkItem.attempt_count < WorkItem.max_attempts, or_(
            and_(WorkItem.status == "queued", _due(WorkItem.available_at, dialect)),
        ))
        query = select(WorkItem.id).where(eligible).order_by(WorkItem.available_at, WorkItem.created_at, WorkItem.id).limit(1)
        if job_id is not None:
            query = query.where(WorkItem.job_id == job_id)
        if kind is not None:
            query = query.where(WorkItem.kind == kind)
        if dialect == "postgresql":
            query = query.with_for_update(skip_locked=True)
        token = str(uuid4())
        # One conditional UPDATE is the first statement on SQLite.
        row = db.execute(update(WorkItem).where(WorkItem.id == query.scalar_subquery(), eligible)
            .values(status="running", worker_id=worker_id, claim_token=token,
                    lease_expires_at=_future(dialect, lease_seconds),
                    attempt_count=WorkItem.attempt_count + 1, completed_at=None)
            .returning(WorkItem.id, WorkItem.job_id, WorkItem.kind)).first()
        db.commit()
        return Claim(row.id, row.job_id, row.kind, worker_id, token) if row else None


def renew_claim(factory, claim, *, lease_seconds=LEASE_SECONDS):
    with factory() as db:
        dialect = _dialect(db)
        changed = db.execute(update(WorkItem).where(_owned(claim, dialect))
                             .values(lease_expires_at=_future(dialect, lease_seconds))).rowcount
        db.commit()
        return changed == 1


def _guard(session, claim):
    # Take a database write lock in the same transaction as the output.
    # A competing claim cannot replace the token until this transaction ends.
    dialect = _dialect(session)
    changed = session.connection().execute(update(WorkItem).where(_owned(claim, dialect))
        .values(updated_at=WorkItem.updated_at)).rowcount
    if changed != 1:
        raise LeaseLost("The worker no longer owns this work item")


def fenced_factory(factory, claim):
    def open_session():
        session = factory()
        event.listen(session, "before_commit", lambda db: _guard(db, claim))
        return session
    return open_session


def _reset_interrupted(db, claim):
    """Reset only unfinished records belonging to this execution."""
    job = db.get(Job, claim.job_id)
    if job is None:
        raise ValueError("Processing job was not found")
    if claim.kind == "preprocessing":
        if job.status in ("running", "extracting_audio", "sampling_frames", "ready_for_transcription"):
            job.status = "queued"
    if claim.kind == "pipeline":
        run = db.query(PipelineRun).filter_by(job_id=job.id).one_or_none()
        if run and run.status == "processing":
            run.status = run.stage = "queued"
            run.started_at = None
    kinds = ("transcription", "visual_analysis", "recipe_generation") if claim.kind == "pipeline" else (claim.kind,)
    for kind, model, active in (
        ("transcription", Transcript, ("uploading", "in_progress")),
        ("visual_analysis", VisualAnalysis, ("processing",)),
        ("recipe_generation", RecipeGeneration, ("processing",)),
    ):
        if kind in kinds:
            record = db.query(model).filter_by(job_id=job.id).one_or_none()
            if record and record.status in active:
                record.status = "queued"
                record.error_details = None
                record.started_at = record.completed_at = None
                if model is VisualAnalysis:
                    record.observations = None
                # Keep AWS job identity for diagnosis; provider execution may require a new job.
    db.commit()


def _outcome(db, claim):
    if claim.kind == "preprocessing":
        record = db.get(Job, claim.job_id)
        return (record.status, record.error_message) if record else ("failed", "Job missing")
    model = {"pipeline": PipelineRun, "transcription": Transcript,
             "visual_analysis": VisualAnalysis, "recipe_generation": RecipeGeneration}[claim.kind]
    record = db.query(model).filter_by(job_id=claim.job_id).one_or_none()
    return (record.status, record.error_details) if record else ("failed", "Stage record missing")


def _terminal_state(db, claim, message):
    now = datetime.now(timezone.utc)
    if claim.kind == "preprocessing":
        job = db.get(Job, claim.job_id)
        if job and job.status != "completed":
            job.status = "failed"
            job.error_message = message
            job.completed_at = now
            if job.upload:
                from app.models.upload import UploadStatus
                job.upload.status = UploadStatus.FAILED
    else:
        model = {"pipeline": PipelineRun, "transcription": Transcript,
                 "visual_analysis": VisualAnalysis, "recipe_generation": RecipeGeneration}[claim.kind]
        record = db.query(model).filter_by(job_id=claim.job_id).one_or_none()
        if record and record.status != "completed":
            record.status = "failed"
            record.error_details = message
            record.completed_at = now
            if claim.kind == "pipeline":
                record.failed_stage = record.failed_stage or record.stage
                record.stage = "failed"
                # Release interrupted stage records so an explicit retry can proceed.
                for stage_model, active in (
                    (Transcript, ("queued", "uploading", "in_progress")),
                    (VisualAnalysis, ("queued", "processing")),
                    (RecipeGeneration, ("queued", "processing")),
                ):
                    stage = db.query(stage_model).filter_by(job_id=claim.job_id).one_or_none()
                    if stage and stage.status in active:
                        stage.status = "failed"
                        stage.error_details = message
                        stage.completed_at = now


def finish_claim(factory, claim, *, error=None):
    """Publish terminal state and release the claim in one fenced transaction."""
    fenced = fenced_factory(factory, claim)
    with fenced() as db:
        _guard(db, claim)
        item = db.get(WorkItem, claim.item_id)
        if error:
            _terminal_state(db, claim, error)
        item.status = "failed" if error else "completed"
        item.error_details = error
        item.completed_at = datetime.now(timezone.utc)
        item.worker_id = item.claim_token = item.lease_expires_at = None
        # The claim is locked until the terminal transition commits.
        db.commit()


def retry_claim(factory, claim, error):
    """Schedule an explicitly safe transient failure, preserving its attempt.

    The worker must still own an unexpired lease. If the attempt budget is
    exhausted, publish a terminal failure instead.
    """
    message = public_error(str(error) or "Transient processing failure.")
    with factory() as db:
        dialect = _dialect(db)
        if db.execute(update(WorkItem).where(_owned(claim, dialect)).values(
            updated_at=WorkItem.updated_at
        )).rowcount != 1:
            raise LeaseLost("The worker no longer owns this work item")
        item = db.get(WorkItem, claim.item_id)
        if item.attempt_count >= item.max_attempts:
            db.rollback()
            finish_claim(factory, claim, error=message)
            return False
        item.status = "queued"
        item.worker_id = item.claim_token = item.lease_expires_at = None
        item.error_details = message
        item.completed_at = None
        item.available_at = datetime.now(timezone.utc) + timedelta(seconds=_backoff(item.attempt_count))
        db.commit()
        return True


def reap_exhausted(factory):
    """Fail expired last attempts without publishing through an expired claim."""
    with factory() as db:
        dialect = _dialect(db)
        rows = db.execute(update(WorkItem).where(
            WorkItem.status == "running", WorkItem.lease_expires_at.is_not(None),
            _due(WorkItem.lease_expires_at, dialect), WorkItem.attempt_count >= WorkItem.max_attempts
        ).values(status="failed", worker_id=None, claim_token=None, lease_expires_at=None,
                 error_details="Worker lease expired after the final attempt.",
                 completed_at=datetime.now(timezone.utc))
          .returning(WorkItem.id, WorkItem.job_id, WorkItem.kind)).all()
        for row in rows:
            claim = Claim(row.id, row.job_id, row.kind, "", "")
            status, _ = _outcome(db, claim)
            if status == "completed":
                item = db.get(WorkItem, row.id)
                item.status = "completed"
                item.error_details = None
            else:
                _terminal_state(db, claim, "Worker lease expired after the final attempt.")
        db.commit()


def execute_one(factory, settings, job_id=None, kind=None, worker_id=None):
    from app.workers.preprocessing import run_preprocessing
    from app.workers.pipeline import run_pipeline
    from app.workers.transcription import run_transcription
    from app.workers.visual_analysis import run_visual_analysis
    from app.workers.recipe_generation import run_recipe_generation

    worker_id = worker_id or str(uuid4())
    reap_exhausted(factory)
    claim = claim_work(factory, worker_id, job_id=job_id, kind=kind)
    if claim is None:
        return False
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(LEASE_SECONDS / 3):
            try:
                if not renew_claim(factory, claim):
                    return
            except Exception:
                log.exception("Could not renew work lease %s", claim.item_id)
                return

    thread = threading.Thread(target=heartbeat, name="andaaz-lease", daemon=True)
    thread.start()
    fenced = fenced_factory(factory, claim)
    try:
        with fenced() as db:
            _reset_interrupted(db, claim)
        with fenced() as db:
            if claim.kind == "pipeline":
                record = db.query(PipelineRun).filter_by(job_id=claim.job_id).one()
                target = record.id
            elif claim.kind == "preprocessing":
                target = claim.job_id
            else:
                model = {"transcription": Transcript, "visual_analysis": VisualAnalysis,
                         "recipe_generation": RecipeGeneration}[claim.kind]
                target = db.query(model).filter_by(job_id=claim.job_id).one().id
        fn = {"preprocessing": run_preprocessing, "pipeline": run_pipeline,
              "transcription": run_transcription, "visual_analysis": run_visual_analysis,
              "recipe_generation": run_recipe_generation}[claim.kind]
        fn(target, fenced, settings)
        with fenced() as db:
            status, error = _outcome(db, claim)
        if status != "completed":
            finish_claim(factory, claim, error=error or "Processing did not complete.")
        else:
            finish_claim(factory, claim)
    except LeaseLost:
        log.info("Work claim expired or was replaced: %s", claim.item_id)
    except RetryableWorkError as exc:
        try:
            if retry_claim(factory, claim, str(exc)):
                log.warning("Scheduled safe transient retry for work item %s", claim.item_id)
        except LeaseLost:
            log.info("Transient failure arrived after claim loss: %s", claim.item_id)
    except Exception as exc:
        log.exception("Work execution failed: %s", claim.item_id)
        try:
            finish_claim(factory, claim, error=public_error(str(exc) or exc.__class__.__name__))
        except LeaseLost:
            pass
    finally:
        stop.set()
        thread.join()
    return True


class DurableDispatcher:
    """Bounded polling workers; notifications only reduce queue latency."""
    def __init__(self, factory, settings):
        if not 1 <= settings.durable_worker_count <= 8:
            raise ValueError("DURABLE_WORKER_COUNT must be between 1 and 8")
        self.factory, self.settings = factory, settings
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.threads = []

    def start(self):
        for _ in range(self.settings.durable_worker_count):
            worker_id = str(uuid4())
            thread = threading.Thread(target=self._loop, args=(worker_id,), daemon=True, name="andaaz-worker")
            self.threads.append(thread)
            thread.start()

    def _loop(self, worker_id):
        while not self.stop.is_set():
            try:
                if execute_one(self.factory, self.settings, worker_id=worker_id):
                    continue
            except Exception:
                log.exception("Durable worker polling failed")
            self.wake.wait(POLL_SECONDS)
            self.wake.clear()

    def submit(self, function, *args):
        # A committed item is discoverable even when notification fails.
        self.wake.set()

    def shutdown(self, wait=True, **kwargs):
        self.stop.set()
        self.wake.set()
        if wait:
            for thread in self.threads:
                thread.join()


def notify_work(request, job_id, kind):
    try:
        request.app.state.executor.submit(execute_one, request.app.state.session_factory,
                                          request.app.state.settings, job_id, kind)
    except Exception:
        log.exception("Work notification failed; queued item remains available")
