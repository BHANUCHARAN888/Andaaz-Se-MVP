"""Guest-scoped pipeline orchestration endpoints."""
from datetime import datetime, timezone
from uuid import uuid4
from uuid import UUID
from pathlib import Path
import logging
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.database.session import get_session
from app.models.job import Job
from app.models.pipeline_run import PipelineRun
from app.models.recipe import Recipe
from app.models.transcript import Transcript
from app.models.visual_analysis import VisualAnalysis
from app.models.recipe_generation import RecipeGeneration
from app.schemas.pipeline import PipelineRead, PipelineRequest
from app.services.transcribe_service import TranscriptionConfigurationError, validate_transcription_settings
from app.services.frame_only_service import is_frames_only
from app.services.derived_media import resolve_audio, resolve_job_frames
from app.services.derived_artifact_storage import ArtifactStorageError
from app.services.visual_analysis_service import (
    BedrockConfigurationError,
    validate_bedrock_settings,
)
from app.services.durable_work import enqueue_work, notify_work

router = APIRouter()
logger = logging.getLogger(__name__)
def _read(run: PipelineRun, db: Session) -> dict:
    recipe = db.query(Recipe).filter(Recipe.job_id == run.job_id).one_or_none()
    analysis = db.query(VisualAnalysis).filter(VisualAnalysis.job_id == run.job_id).one_or_none()
    visual_status = analysis.status if analysis is not None else None
    return {"id": run.id, "job_id": run.job_id, "status": run.status, "stage": run.stage,
        "failed_stage": run.failed_stage, "error_details": run.error_details,
        "visual_analysis_status": visual_status,
        "visual_analysis_error": analysis.error_details if analysis is not None and analysis.status == "failed" else None,
        "visual_analysis_mode": analysis.analysis_mode if analysis is not None and analysis.status == "completed" else None,
        "partial_completion": run.status == "completed" and (
            visual_status != "completed" or (analysis is not None and is_frames_only(analysis))
        ),
        "recipe_id": recipe.id if recipe else None, "created_at": run.created_at,
        "updated_at": run.updated_at, "started_at": run.started_at, "completed_at": run.completed_at}

def _validate_guest(job: Job | None, guest_id: UUID) -> None:
    if job is None or job.upload.guest is None or job.upload.guest.public_id != str(guest_id):
        raise HTTPException(404, "Job was not found for this guest")

def _has_extractable_audio(job: Job) -> bool:
    result = job.result or {}
    return bool(result.get("audio_path") or result.get("audio_extracted"))

def _validate_prerequisites(job: Job, settings: Settings, db: Session) -> None:
    transcript = job.transcript
    analysis = job.visual_analysis
    existing_recipe = db.query(Recipe).filter(Recipe.job_id == job.id).one_or_none()
    has_audio = _has_extractable_audio(job)
    if has_audio and (transcript is None or transcript.status != "completed"):
        try:
            validate_transcription_settings(settings)
        except TranscriptionConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
        try:
            with resolve_audio(job.result or {}, settings):
                pass
        except (ArtifactStorageError, ValueError) as exc:
            raise HTTPException(409, "This job has no valid extracted audio; retry local preprocessing") from exc
    recipe_provider = settings.resolved_recipe_generation_provider()
    visual_unavailable = analysis is None or analysis.status != "completed" or is_frames_only(analysis)
    transcript_ready = transcript is not None and transcript.status == "completed"
    if existing_recipe is None and recipe_provider == "aws_strands" and not (visual_unavailable and transcript_ready):
        try:
            validate_bedrock_settings(settings)
        except BedrockConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
        if not settings.aws_recipe_model_id:
            raise HTTPException(503, "AWS_RECIPE_MODEL_ID must be configured for recipe generation")
    if analysis is not None and analysis.status == "completed":
        if is_frames_only(analysis):
            try:
                with resolve_job_frames(job.result or {}, settings, recorded=True):
                    pass
            except (ValueError, ArtifactStorageError) as exc:
                raise HTTPException(409, str(exc)) from exc
            if analysis.observations:
                raise HTTPException(409, "Frame-only analysis must not contain semantic observations")
        elif not analysis.observations:
            raise HTTPException(409, "Completed visual analysis contains no observations")

def _ensure_no_active_stage(db: Session, job_id: str) -> None:
    for model, states in ((Transcript, ("queued", "uploading", "in_progress")), (VisualAnalysis, ("queued", "processing")), (RecipeGeneration, ("queued", "processing"))):
        active = db.query(model).filter(model.job_id == job_id, model.status.in_(states)).first()
        if active:
            raise HTTPException(409, f"{model.__tablename__} processing is already active")

@router.post("/jobs/{job_id}/pipeline", response_model=PipelineRead, status_code=status.HTTP_202_ACCEPTED, tags=["pipeline"])
def start_pipeline(job_id: str, payload: PipelineRequest, request: Request, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    _validate_guest(job, payload.guest_id)
    assert job is not None
    if job.status != "completed":
        raise HTTPException(409, "Local video preprocessing must complete before the pipeline can start")
    run = db.query(PipelineRun).filter(PipelineRun.job_id == job_id).one_or_none()
    if run is not None:
        if payload.retry:
            if run.status != "failed":
                raise HTTPException(409, "Only a failed pipeline can be retried")
            _validate_prerequisites(job, request.app.state.settings, db)
            _ensure_no_active_stage(db, job_id)
            changed = db.execute(update(PipelineRun).where(PipelineRun.id == run.id, PipelineRun.status == "failed").values(status="queued", stage="queued", context={"dish_name": payload.dish_name, "cook_name": payload.cook_name, "language": payload.language}, error_details=None, failed_stage=None, started_at=None, completed_at=None, updated_at=datetime.now(timezone.utc))).rowcount
            if changed != 1:
                db.rollback()
                raise HTTPException(409, "Pipeline retry is already in progress")
            enqueue_work(db, job_id, "pipeline", retry=True)
            db.commit()
            db.refresh(run)
        else:
            return _read(run, db)
    else:
        _validate_prerequisites(job, request.app.state.settings, db)
        _ensure_no_active_stage(db, job_id)
        run = PipelineRun(id=str(uuid4()), job_id=job_id, status="queued", stage="queued", context={"dish_name": payload.dish_name, "cook_name": payload.cook_name, "language": payload.language})
        db.add(run)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            run = db.query(PipelineRun).filter(PipelineRun.job_id == job_id).one()
            return _read(run, db)
        enqueue_work(db, job_id, "pipeline")
        db.commit()
        db.refresh(run)
    notify_work(request, job_id, "pipeline")
    return _read(run, db)

@router.get("/jobs/{job_id}/pipeline", response_model=PipelineRead, tags=["pipeline"])
def get_pipeline(job_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    _validate_guest(job, guest_id)
    run = db.query(PipelineRun).filter(PipelineRun.job_id == job_id).one_or_none()
    if run is None:
        raise HTTPException(404, "Pipeline has not been requested for this job")
    return _read(run, db)
