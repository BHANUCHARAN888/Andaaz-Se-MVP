"""Background processing for Strands recipe generation."""
from datetime import datetime, timezone
import logging
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.recipe import Recipe
from app.models.recipe_generation import RecipeGeneration
from app.models.recipe_step import RecipeStep
from app.models.evidence import Evidence
from app.services.recipe_generation_service import source_registry, validate_and_materialize
from app.agents.recipe_agent import generate_recipe_draft
from app.services.errors import public_error

logger = logging.getLogger(__name__)

def _now():
    return datetime.now(timezone.utc)

def _mark_failed(factory: sessionmaker[Session], generation_id: str, message: str) -> None:
    with factory() as db:
        generation = db.get(RecipeGeneration, generation_id)
        if generation:
            generation.status = "failed"
            generation.error_details = public_error(message, 2000)
            generation.completed_at = _now()
            db.commit()

def run_recipe_generation(generation_id: str, factory: sessionmaker[Session], settings: Settings) -> None:
    try:
        with factory() as db:
            generation = db.get(RecipeGeneration, generation_id)
            if generation is None or generation.status != "queued":
                return
            job = generation.job
            transcript = job.transcript
            analysis = job.visual_analysis
            if transcript is None or transcript.status != "completed" or not transcript.segments:
                raise ValueError("A completed transcript with timestamped speech segments is required")
            if analysis is None or analysis.status != "completed" or not analysis.observations:
                raise ValueError("A completed visual analysis with frame observations is required")
            segments = list(transcript.segments)
            observations = list(analysis.observations)
            generation.status = "processing"
            generation.started_at = _now()
            generation.error_details = None
            db.commit()
        draft = generate_recipe_draft(settings, segments, observations)
        sources = source_registry(segments, observations)
        materialized = validate_and_materialize(draft, sources)
        with factory() as db:
            generation = db.get(RecipeGeneration, generation_id)
            if generation is None or generation.status != "processing":
                return
            job = generation.job
            recipe = Recipe(
                job_id=job.id,
                guest_id=job.upload.guest_id,
                title=materialized["title"],
                cook_name=getattr(job, "cook_name", None),
                description=materialized["description"],
                language="English",
                ingredients=materialized["ingredients"],
            )
            for position, step_data in enumerate(materialized["steps"], start=1):
                step = RecipeStep(position=position, instruction=step_data["instruction"], timestamp_seconds=step_data["timestamp_seconds"], spoken_phrase=step_data["spoken_phrase"], visual_cue=step_data["visual_cue"], confidence=step_data["confidence"], uncertainty=step_data["uncertainty"])
                step.evidence = [Evidence(evidence_type=evidence["evidence_type"], content=evidence["content"], timestamp_seconds=evidence["timestamp_seconds"], source_reference=evidence["source_reference"], confidence=evidence["confidence"]) for evidence in step_data["evidence"]]
                recipe.steps.append(step)
            db.add(recipe)
            generation.status = "completed"
            generation.completed_at = _now()
            generation.error_details = None
            db.commit()
    except Exception as exc:
        logger.exception("Recipe generation failed for record %s", generation_id)
        _mark_failed(factory, generation_id, public_error(str(exc) or exc.__class__.__name__, 2000))
