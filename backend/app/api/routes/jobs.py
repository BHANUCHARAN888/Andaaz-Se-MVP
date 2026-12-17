"""Idempotent local preprocessing job endpoints."""
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import desc, update
from sqlalchemy.orm import Session
from app.database.session import get_session
from app.models.job import Job, JobStatus
from app.models.pipeline_run import PipelineRun
from app.models.upload import Upload
from app.models.guest import Guest
from app.schemas.job import JobCreate, JobRead
from app.services.errors import public_error
from app.workers.preprocessing import run_preprocessing
import logging

router = APIRouter()
logger = logging.getLogger(__name__)
def _job_response(job: Job) -> dict:
    result = dict(job.result) if job.result is not None else None
    if result is not None:
        result.pop("audio_path", None)
        result["frames"] = [{"timestamp_seconds": frame.get("timestamp_seconds")} for frame in result.get("frames", [])]
    return {"id": job.id, "upload_id": job.upload_id, "guest_id": job.guest_id,
        "status": job.status, "error_message": public_error(job.error_message) if job.error_message else None,
        "result": result, "created_at": job.created_at, "updated_at": job.updated_at,
        "started_at": job.started_at, "completed_at": job.completed_at}

class JobRetry(BaseModel):
    guest_id: UUID

def _check_guest(upload: Upload, guest_id: UUID | None, db: Session) -> None:
    if guest_id is None:
        return
    try:
        normalized = str(UUID(str(guest_id)))
    except ValueError:
        raise HTTPException(404, "Upload was not found for this guest") from None
    guest = db.query(Guest).filter(Guest.public_id == normalized).one_or_none()
    if guest is None or upload.guest_id != guest.id:
        raise HTTPException(404, "Upload was not found for this guest")

@router.post("/jobs", response_model=JobRead, status_code=status.HTTP_202_ACCEPTED, tags=["jobs"])
def create_job(payload: JobCreate, request: Request, db: Session = Depends(get_session)) -> dict:
    upload = db.get(Upload, payload.upload_id)
    if upload is None:
        raise HTTPException(404, "Upload was not found")
    _check_guest(upload, payload.guest_id, db)
    job = db.query(Job).filter(Job.upload_id == upload.id).order_by(desc(Job.created_at)).first()
    if job is not None:
        return _job_response(job)
    job = Job(upload_id=upload.id, status=JobStatus.QUEUED.value)
    db.add(job)
    db.commit()
    db.refresh(job)
    try:
        request.app.state.executor.submit(run_preprocessing, job.id, request.app.state.session_factory, request.app.state.settings)
    except Exception as exc:
        logger.exception("Could not queue preprocessing for job %s", job.id)
        job.status = JobStatus.FAILED.value
        job.error_message = "Could not queue video preprocessing. Retry the job."
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Could not queue video preprocessing") from exc
    return _job_response(job)

@router.post("/jobs/{job_id}/retry", response_model=JobRead, status_code=status.HTTP_202_ACCEPTED, tags=["jobs"])
def retry_job(job_id: str, payload: JobRetry, request: Request, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    try:
        guest = db.query(Guest).filter(Guest.public_id == str(payload.guest_id)).one_or_none()
    except ValueError:
        guest = None
    if job is None or guest is None or job.upload.guest_id != guest.id:
        raise HTTPException(404, "Job was not found for this guest")
    if job.status != JobStatus.FAILED.value:
        raise HTTPException(409, "Only a failed preprocessing job can be retried")
    if db.query(PipelineRun).filter(PipelineRun.job_id == job.id, PipelineRun.status.in_(("queued", "processing"))).first():
        raise HTTPException(409, "The processing pipeline is already active")
    changed = db.execute(update(Job).where(Job.id == job.id, Job.status == JobStatus.FAILED.value).values(status=JobStatus.QUEUED.value, error_message=None, started_at=None, completed_at=None, updated_at=datetime.now(timezone.utc))).rowcount
    db.commit()
    if changed != 1:
        raise HTTPException(409, "Preprocessing retry is already in progress")
    db.refresh(job)
    try:
        request.app.state.executor.submit(run_preprocessing, job.id, request.app.state.session_factory, request.app.state.settings)
    except Exception as exc:
        logger.exception("Could not queue preprocessing retry for job %s", job.id)
        job.status = JobStatus.FAILED.value
        job.error_message = "Could not queue video preprocessing. Retry the job."
        job.completed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Could not queue video preprocessing") from exc
    return _job_response(job)

@router.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
def get_job(job_id: str, guest_id: UUID | None = None, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    if guest_id is not None:
        try:
            guest = db.query(Guest).filter(Guest.public_id == str(guest_id)).one_or_none()
        except ValueError:
            guest = None
    else:
        guest = None
    if job is None or (guest_id is not None and (guest is None or job.upload.guest_id != guest.id)):
        raise HTTPException(404, "Job was not found")
    return _job_response(job)
