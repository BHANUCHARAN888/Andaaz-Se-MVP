"""Start and inspect Amazon Transcribe jobs without blocking HTTP requests."""
from datetime import datetime, timezone
from uuid import uuid4
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.database.session import get_session
from app.models.job import Job
from app.models.pipeline_run import PipelineRun
from app.models.transcript import Transcript
from app.schemas.transcript import ManualTranscriptRequest, TranscriptRead, TranscriptionRequest
from app.services.manual_transcript_service import (
    ManualTranscriptConflict, ManualTranscriptInvalid, save_manual_transcript,
)
from app.services.transcribe_service import TranscriptionConfigurationError, validate_transcription_settings
from app.services.derived_media import resolve_audio
from app.services.derived_artifact_storage import ArtifactStorageError
from app.services.durable_work import enqueue_work, notify_work

router = APIRouter()


def _owned_job(job_id: str, guest_id: UUID, db: Session) -> Job:
    job = db.get(Job, job_id)
    if job is None or job.upload.guest is None or job.upload.guest.public_id != str(guest_id):
        raise HTTPException(404, "Processing job was not found for this guest")
    return job


@router.post("/jobs/{job_id}/transcription", response_model=TranscriptRead, status_code=status.HTTP_202_ACCEPTED, tags=["transcription"])
def start_transcription(job_id: str, request: Request, guest_id: UUID, payload: TranscriptionRequest = TranscriptionRequest(), db: Session = Depends(get_session)) -> Transcript:
    job = _owned_job(job_id, guest_id, db)
    if job.status != "completed":
        raise HTTPException(409, "Local media preprocessing must complete before transcription")
    if db.query(PipelineRun).filter(PipelineRun.job_id == job_id, PipelineRun.status.in_(("queued", "processing"))).first():
        raise HTTPException(409, "The processing pipeline is active; manage retries through its endpoint")
    settings: Settings = request.app.state.settings
    if not ((job.result or {}).get("audio_artifact") or (job.result or {}).get("audio_path")):
        raise HTTPException(409, "This video has no extractable audio stream")
    try:
        with resolve_audio(job.result or {}, settings):
            pass
    except (ArtifactStorageError, ValueError) as exc:
        raise HTTPException(409, "Extracted audio is unavailable; rerun local preprocessing") from exc
    try:
        validate_transcription_settings(settings, payload.language_code)
    except TranscriptionConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    transcript = db.query(Transcript).filter(Transcript.job_id == job_id).one_or_none()
    if transcript is not None:
        if payload.retry:
            if transcript.status != "failed":
                raise HTTPException(409, "Only a failed transcription can be explicitly retried")
            # Compare-and-set prevents two simultaneous retry requests from both
            # queueing a billable AWS transcription job.
            changed = db.execute(
                update(Transcript)
                .where(Transcript.id == transcript.id, Transcript.status == "failed")
                .values(
                    status="queued",
                    text=None,
                    segments=None,
                    detected_languages=None,
                    aws_job_id=None,
                    error_details=None,
                    started_at=None,
                    completed_at=None,
                    requested_language_code=payload.language_code,
                    updated_at=datetime.now(timezone.utc),
                )
            ).rowcount
            if changed != 1:
                db.rollback()
                db.refresh(transcript)
                raise HTTPException(409, "Transcription retry is already in progress")
            db.refresh(transcript)
        else:
            return transcript
    else:
        transcript = Transcript(
            id=str(uuid4()),
            job_id=job_id,
            requested_language_code=payload.language_code,
            status="queued",
        )
        db.add(transcript)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            return db.query(Transcript).filter(Transcript.job_id == job_id).one()
        db.refresh(transcript)
    enqueue_work(db, job_id, "transcription", retry=payload.retry)
    db.commit()
    db.refresh(transcript)
    notify_work(request, job_id, "transcription")
    return transcript

@router.post("/jobs/{job_id}/transcription/manual", response_model=TranscriptRead,
             status_code=status.HTTP_201_CREATED, tags=["transcription"])
def submit_manual_transcript(job_id: str, guest_id: UUID, payload: ManualTranscriptRequest,
                             response: Response, db: Session = Depends(get_session)) -> Transcript:
    # Serialize the checks and insert against other SQLite writers.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    else:
        db.query(Job).filter(Job.id == job_id).with_for_update().first()
    job = _owned_job(job_id, guest_id, db)
    try:
        transcript, created = save_manual_transcript(db, job, payload)
    except ManualTranscriptInvalid as exc:
        raise HTTPException(422, str(exc)) from exc
    except ManualTranscriptConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    if not created:
        response.status_code = status.HTTP_200_OK
    return transcript


@router.get("/jobs/{job_id}/transcription", response_model=TranscriptRead, tags=["transcription"])
def get_transcription(job_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> Transcript:
    _owned_job(job_id, guest_id, db)
    transcript = db.query(Transcript).filter(Transcript.job_id == job_id).one_or_none()
    if transcript is None:
        raise HTTPException(404, "Transcription has not been requested for this job")
    return transcript
