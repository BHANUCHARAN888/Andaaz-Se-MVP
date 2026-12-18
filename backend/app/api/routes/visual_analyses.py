"""Start and inspect per-frame Bedrock visual analysis."""
from datetime import datetime, timezone
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.database.session import get_session
from app.models.job import Job
from app.models.pipeline_run import PipelineRun
from app.models.visual_analysis import VisualAnalysis
from app.schemas.visual_analysis import VisualAnalysisRead, VisualAnalysisRequest
from app.services.demo_service import DEMO_VISUAL_MODEL_ID
from app.services.visual_analysis_service import (
    VisualAnalysisConfigurationError,
    validate_visual_analysis_settings,
)
from app.workers.visual_analysis import run_visual_analysis

router = APIRouter()


def _owned_job(job_id: str, guest_id: UUID, db: Session) -> Job:
    job = db.get(Job, job_id)
    if job is None or job.upload.guest is None or job.upload.guest.public_id != str(guest_id):
        raise HTTPException(404, "Processing job was not found for this guest")
    return job


@router.post("/jobs/{job_id}/visual-analysis", response_model=VisualAnalysisRead, status_code=status.HTTP_202_ACCEPTED, tags=["visual analysis"])
def start_visual_analysis(job_id: str, request: Request, guest_id: UUID, payload: VisualAnalysisRequest = VisualAnalysisRequest(), db: Session = Depends(get_session)) -> VisualAnalysis:
    job = _owned_job(job_id, guest_id, db)
    if job.status != "completed":
        raise HTTPException(409, "Local media preprocessing must complete before visual analysis")
    if db.query(PipelineRun).filter(PipelineRun.job_id == job_id, PipelineRun.status.in_(("queued", "processing"))).first():
        raise HTTPException(409, "The processing pipeline is active; manage retries through its endpoint")
    if not (job.result or {}).get("frames"):
        raise HTTPException(409, "This job has no sampled frames; rerun local preprocessing")
    settings: Settings = request.app.state.settings
    try:
        provider = validate_visual_analysis_settings(settings)
    except VisualAnalysisConfigurationError as exc:
        raise HTTPException(503, str(exc)) from exc
    model_id = (
        DEMO_VISUAL_MODEL_ID
        if provider == "demo"
        else settings.ollama_vision_model
        if provider == "ollama"
        else settings.aws_bedrock_model_id
    )
    analysis = db.query(VisualAnalysis).filter(VisualAnalysis.job_id == job_id).one_or_none()
    if analysis is not None:
        if not payload.retry:
            return analysis
        if analysis.status != "failed":
            raise HTTPException(409, "Only a failed visual analysis can be explicitly retried")
        changed = db.execute(
            update(VisualAnalysis)
            .where(VisualAnalysis.id == analysis.id, VisualAnalysis.status == "failed")
            .values(
                status="queued",
                model_id=model_id,
                observations=None,
                error_details=None,
                started_at=None,
                completed_at=None,
                updated_at=datetime.now(timezone.utc),
            )
        ).rowcount
        db.commit()
        if changed != 1:
            db.refresh(analysis)
            raise HTTPException(409, "Visual analysis retry is already in progress")
        db.refresh(analysis)
    else:
        analysis = VisualAnalysis(
            id=str(uuid4()),
            job_id=job_id,
            status="queued",
            model_id=model_id,
        )
        db.add(analysis)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return db.query(VisualAnalysis).filter(VisualAnalysis.job_id == job_id).one()
        db.refresh(analysis)
    try:
        request.app.state.executor.submit(
            run_visual_analysis, analysis.id, request.app.state.session_factory, settings
        )
    except Exception as exc:
        analysis.status = "failed"
        analysis.error_details = f"Could not queue visual analysis worker: {exc}"
        analysis.completed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Could not queue visual analysis worker") from exc
    return analysis

@router.get("/jobs/{job_id}/visual-analysis", response_model=VisualAnalysisRead, tags=["visual analysis"])
def get_visual_analysis(job_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> VisualAnalysis:
    _owned_job(job_id, guest_id, db)
    analysis = db.query(VisualAnalysis).filter(VisualAnalysis.job_id == job_id).one_or_none()
    if analysis is None:
        raise HTTPException(404, "Visual analysis has not been requested for this job")
    return analysis
