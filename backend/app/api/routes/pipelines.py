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
from app.services.visual_analysis_service import (
    BedrockConfigurationError,
    VisualAnalysisConfigurationError,
    validate_bedrock_settings,
    validate_visual_analysis_settings,
)
from app.workers.pipeline import run_pipeline

router = APIRouter()
logger = logging.getLogger(__name__)
def _read(run: PipelineRun, db: Session) -> dict:
    recipe = db.query(Recipe).filter(Recipe.job_id == run.job_id).one_or_none()
    return {"id": run.id, "job_id": run.job_id, "status": run.status, "stage": run.stage,
        "failed_stage": run.failed_stage, "error_details": run.error_details,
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
        audio = (job.result or {}).get("audio_path")
        if not audio or not Path(audio).is_file() or not Path(audio).resolve().is_relative_to(Path(settings.audio_dir).resolve()):
            raise HTTPException(409, "This job has no valid extracted audio; retry local preprocessing")
    recipe_is_demo = settings.resolved_recipe_generation_provider() == "demo"
    if analysis is None or analysis.status != "completed":
        try:
            validate_visual_analysis_settings(settings)
        except VisualAnalysisConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
    if existing_recipe is None and not recipe_is_demo:
        try:
            validate_bedrock_settings(settings)
        except BedrockConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
        if not settings.aws_recipe_model_id:
            raise HTTPException(503, "AWS_RECIPE_MODEL_ID must be configured for recipe generation")
    if analysis is None or analysis.status != "completed":
        frames = (job.result or {}).get("frames", [])
        if not frames:
            raise HTTPException(409, "This job has no sampled frames; retry local preprocessing")
        frame_root = Path(settings.frames_dir).resolve()
        if any(not Path(frame.get("path", "")).is_file() or not Path(frame["path"]).resolve().is_relative_to(frame_root) for frame in frames):
            raise HTTPException(409, "One or more sampled frames are missing; retry local preprocessing")
    if analysis is not None and analysis.status == "completed" and not analysis.observations:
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
            db.commit()
            if changed != 1:
                raise HTTPException(409, "Pipeline retry is already in progress")
            db.refresh(run)
        else:
            return _read(run, db)
    else:
        _validate_prerequisites(job, request.app.state.settings, db)
        _ensure_no_active_stage(db, job_id)
        run = PipelineRun(id=str(uuid4()), job_id=job_id, status="queued", stage="queued", context={"dish_name": payload.dish_name, "cook_name": payload.cook_name, "language": payload.language})
        db.add(run)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            run = db.query(PipelineRun).filter(PipelineRun.job_id == job_id).one()
            return _read(run, db)
        db.refresh(run)
    try:
        request.app.state.executor.submit(run_pipeline, run.id, request.app.state.session_factory, request.app.state.settings)
    except Exception as exc:
        logger.exception("Could not queue pipeline %s", run.id)
        run.status = "failed"; run.stage = "failed"; run.failed_stage = "queue"
        run.error_details = "Could not queue the pipeline. Retry the request."
        run.completed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Could not queue the processing pipeline") from exc
    return _read(run, db)

@router.get("/jobs/{job_id}/pipeline", response_model=PipelineRead, tags=["pipeline"])
def get_pipeline(job_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    _validate_guest(job, guest_id)
    run = db.query(PipelineRun).filter(PipelineRun.job_id == job_id).one_or_none()
    if run is None:
        raise HTTPException(404, "Pipeline has not been requested for this job")
    return _read(run, db)
