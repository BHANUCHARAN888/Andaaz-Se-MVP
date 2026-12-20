"""Queue and inspect speech-action recipe generation."""
from datetime import datetime, timezone
from uuid import uuid4
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.database.session import get_session
from app.models.job import Job
from app.models.recipe import Recipe
from app.models.recipe_generation import RecipeGeneration
from app.models.pipeline_run import PipelineRun
from app.schemas.recipe_generation import RecipeGenerationRead, RecipeGenerationRequest
from app.services.demo_service import DEMO_RECIPE_MODEL_ID
from app.services.grounded_local_recipe import GROUNDED_LOCAL_MODEL_ID
from app.services.frame_only_service import is_frames_only
from app.services.derived_media import resolve_job_frames
from app.services.derived_artifact_storage import ArtifactStorageError
from app.services.visual_analysis_service import BedrockConfigurationError, validate_bedrock_settings
from app.services.durable_work import enqueue_work, notify_work

router = APIRouter()

def _response(generation: RecipeGeneration, recipe: Recipe | None = None) -> dict:
    recipe_data = None
    if recipe:
        recipe_data = {
            "id": recipe.id, "job_id": recipe.job_id, "guest_id": recipe.guest_public_id,
            "title": recipe.title, "cook_name": recipe.cook_name,
            "description": recipe.description, "language": recipe.language,
            "ingredients": recipe.ingredients,
            "steps": [{"id": step.id, "position": step.position, "instruction": step.instruction,
                "timestamp_seconds": step.timestamp_seconds, "spoken_phrase": step.spoken_phrase,
                "visual_cue": step.visual_cue, "confidence": step.confidence, "uncertainty": step.uncertainty,
                "evidence": [{"id": item.id, "evidence_type": item.evidence_type.value if hasattr(item.evidence_type, "value") else item.evidence_type,
                    "content": item.content, "timestamp_seconds": item.timestamp_seconds,
                    "source_reference": item.source_reference, "confidence": item.confidence} for item in step.evidence]}
                for step in recipe.steps],
        }
    return {"id": generation.id, "job_id": generation.job_id, "status": generation.status,
        "model_id": generation.model_id, "error_details": generation.error_details,
        "recipe": recipe_data, "created_at": generation.created_at, "updated_at": generation.updated_at,
        "started_at": generation.started_at, "completed_at": generation.completed_at}

@router.post("/jobs/{job_id}/recipe-generation", response_model=RecipeGenerationRead, status_code=status.HTTP_202_ACCEPTED, tags=["recipe generation"])
def start_recipe_generation(job_id: str, request: Request, payload: RecipeGenerationRequest, guest_id: UUID, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    if job is None or job.upload.guest is None or job.upload.guest.public_id != str(guest_id):
        raise HTTPException(404, "Processing job was not found for this guest")
    if db.query(PipelineRun).filter(PipelineRun.job_id == job_id, PipelineRun.status.in_(("queued", "processing"))).first():
        raise HTTPException(409, "The processing pipeline is active; manage retries through its endpoint")
    if job.status != "completed":
        raise HTTPException(409, "Local media preprocessing must complete before recipe generation")
    transcript, analysis = job.transcript, job.visual_analysis
    has_audio = bool((job.result or {}).get("audio_path") or (job.result or {}).get("audio_extracted"))
    if transcript is None:
        if has_audio:
            raise HTTPException(409, "A completed transcript is required before recipe generation")
    elif transcript.status != "completed":
        raise HTTPException(409, "Transcription must complete before recipe generation")
    if analysis is None or analysis.status != "completed":
        raise HTTPException(409, "A completed visual analysis is required")
    settings: Settings = request.app.state.settings
    if is_frames_only(analysis):
        if analysis.observations:
            raise HTTPException(409, "Frame-only analysis must not contain semantic observations")
        try:
            with resolve_job_frames(job.result or {}, settings, recorded=True):
                pass
        except (ValueError, ArtifactStorageError) as exc:
            raise HTTPException(409, str(exc)) from exc
    elif not analysis.observations:
        raise HTTPException(409, "A completed visual analysis with observations is required")
    recipe_provider = settings.resolved_recipe_generation_provider()
    if recipe_provider == "aws_strands":
        try:
            validate_bedrock_settings(settings)
        except BedrockConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
    model_id = (DEMO_RECIPE_MODEL_ID if recipe_provider == "demo" else
                GROUNDED_LOCAL_MODEL_ID if recipe_provider == "grounded_local" else settings.aws_recipe_model_id)
    context = {
        "dish_name": payload.dish_name,
        "cook_name": payload.cook_name,
        "language": payload.language,
    }
    generation = db.query(RecipeGeneration).filter(RecipeGeneration.job_id == job_id).one_or_none()
    if generation is not None:
        if payload.retry:
            if generation.status != "failed":
                raise HTTPException(409, "Only failed recipe generation can be explicitly retried")
            changed = db.execute(update(RecipeGeneration).where(RecipeGeneration.id == generation.id, RecipeGeneration.status == "failed").values(status="queued", model_id=model_id, context=context, error_details=None, started_at=None, completed_at=None, updated_at=datetime.now(timezone.utc))).rowcount
            if changed != 1:
                db.rollback()
                db.refresh(generation)
                raise HTTPException(409, "Recipe generation retry is already in progress")
            db.refresh(generation)
        else:
            return _response(generation, db.query(Recipe).filter(Recipe.job_id == job_id).one_or_none())
    else:
        generation = RecipeGeneration(id=str(uuid4()), job_id=job_id, status="queued", model_id=model_id, context=context)
        db.add(generation)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            generation = db.query(RecipeGeneration).filter(RecipeGeneration.job_id == job_id).one()
            return _response(generation, db.query(Recipe).filter(Recipe.job_id == job_id).one_or_none())
        db.refresh(generation)
    enqueue_work(db, job_id, "recipe_generation", retry=payload.retry)
    db.commit()
    db.refresh(generation)
    notify_work(request, job_id, "recipe_generation")
    return _response(generation)

@router.get("/jobs/{job_id}/recipe-generation", response_model=RecipeGenerationRead, tags=["recipe generation"])
def get_recipe_generation(job_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> dict:
    job = db.get(Job, job_id)
    if job is None or job.upload.guest is None or job.upload.guest.public_id != str(guest_id):
        raise HTTPException(404, "Processing job was not found for this guest")
    generation = db.query(RecipeGeneration).filter(RecipeGeneration.job_id == job_id).one_or_none()
    if generation is None:
        raise HTTPException(404, "Recipe generation has not been requested for this job")
    return _response(generation, db.query(Recipe).filter(Recipe.job_id == job_id).one_or_none())
