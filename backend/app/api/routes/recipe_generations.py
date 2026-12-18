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
from app.services.visual_analysis_service import BedrockConfigurationError, validate_bedrock_settings
from app.workers.recipe_generation import run_recipe_generation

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
    if analysis is None or analysis.status != "completed" or not analysis.observations:
        raise HTTPException(409, "A completed visual analysis with observations is required")
    settings: Settings = request.app.state.settings
    recipe_is_demo = settings.resolved_recipe_generation_provider() == "demo"
    if not recipe_is_demo:
        try:
            validate_bedrock_settings(settings)
        except BedrockConfigurationError as exc:
            raise HTTPException(503, str(exc)) from exc
    model_id = DEMO_RECIPE_MODEL_ID if recipe_is_demo else settings.aws_recipe_model_id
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
            db.commit()
            if changed != 1:
                db.refresh(generation)
                raise HTTPException(409, "Recipe generation retry is already in progress")
            db.refresh(generation)
        else:
            return _response(generation, db.query(Recipe).filter(Recipe.job_id == job_id).one_or_none())
    else:
        generation = RecipeGeneration(id=str(uuid4()), job_id=job_id, status="queued", model_id=model_id, context=context)
        db.add(generation)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            generation = db.query(RecipeGeneration).filter(RecipeGeneration.job_id == job_id).one()
            return _response(generation, db.query(Recipe).filter(Recipe.job_id == job_id).one_or_none())
        db.refresh(generation)
    try:
        request.app.state.executor.submit(run_recipe_generation, generation.id, request.app.state.session_factory, settings)
    except Exception as exc:
        generation.status = "failed"
        generation.error_details = f"Could not queue recipe generation worker: {exc}"
        generation.completed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Could not queue recipe generation worker") from exc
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
