"""Background processing for Strands recipe generation."""
from dataclasses import replace
from datetime import datetime, timezone
import logging
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.recipe import Recipe
from app.models.recipe_generation import RecipeGeneration
from app.models.recipe_step import RecipeStep
from app.models.evidence import Evidence
from app.services.demo_service import DEMO_TRANSCRIPT_PREFIX, DEMO_VISUAL_MODEL_ID, is_demo_transcript_segment, is_demo_visual_observation
from app.services.recipe_generation_service import source_registry, validate_and_materialize
from app.agents.recipe_agent import generate_recipe_draft
from app.services.errors import public_error
from app.services.frame_only_service import is_frames_only
from app.services.derived_media import resolve_job_frames
from app.services.derived_artifact_storage import ArtifactStorageError
from app.services.grounded_local_recipe import GROUNDED_LOCAL_MODEL_ID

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
            frames_only = analysis is not None and is_frames_only(analysis)
            visual_unavailable = analysis is None or analysis.status != "completed" or frames_only
            # Release the read transaction before resolving frames or generating a draft.
            db.commit()
            has_audio = bool((job.result or {}).get("audio_path") or (job.result or {}).get("audio_extracted"))
            if transcript is None:
                if has_audio:
                    raise ValueError("A completed transcript is required before recipe generation")
                segments = []
            elif transcript.status != "completed":
                raise ValueError("Transcription failed or did not complete")
            else:
                segments = list(transcript.segments or [])
            frame_metadata = None
            if visual_unavailable:
                observations = []
                generation.model_id = GROUNDED_LOCAL_MODEL_ID
                if frames_only:
                    if analysis.observations:
                        raise ValueError("Frame-only analysis must not contain semantic observations")
                    # Metadata may be passed through for display/diagnostics, but
                    # it is never registered as semantic evidence and cannot
                    # block transcript-only recipe generation if a frame is gone.
                    try:
                        with resolve_job_frames(job.result or {}, settings, recorded=True) as frames:
                            frame_metadata = list(frames)
                    except (ArtifactStorageError, ValueError):
                        frame_metadata = None
            elif is_frames_only(analysis):
                if analysis.observations:
                    raise ValueError("Frame-only analysis must not contain semantic observations")
                with resolve_job_frames(job.result or {}, settings, recorded=True) as frames:
                    frame_metadata = list(frames)
                observations = []
            else:
                if not analysis.observations:
                    raise ValueError("A completed visual analysis with frame observations is required")
                observations = list(analysis.observations)
            if not source_registry(segments, observations):
                raise ValueError("No usable spoken or visual evidence is available to generate a recipe")
            context = dict(generation.context or {})
            generation.status = "processing"
            generation.started_at = _now()
            generation.error_details = None
            db.commit()
        speech_is_demo = bool(
            transcript is not None
            and transcript.source != "user_provided"
            and (
                (transcript.detected_languages and any(isinstance(item, dict) and item.get("demo") is True for item in transcript.detected_languages))
                or str(transcript.text or "").startswith(DEMO_TRANSCRIPT_PREFIX)
                or (bool(segments) and all(is_demo_transcript_segment(seg) for seg in segments))
            )
        )
        visual_is_demo = (analysis.model_id == DEMO_VISUAL_MODEL_ID if analysis is not None else False) or all(is_demo_visual_observation(item) for item in observations)
        generation_settings = settings
        if visual_unavailable:
            if transcript is None or transcript.status != "completed" or not segments:
                raise ValueError("Visual analysis was unavailable. A completed transcript with cooking instructions is required to generate a recipe.")
            # Visual failure must not route through a simulated/demo generator.
            generation_settings = replace(settings, recipe_generation_provider="grounded_local")
        if generation_settings.resolved_recipe_generation_provider() == "grounded_local" and speech_is_demo:
            raise ValueError("Grounded local recipes require a real transcript; simulated speech is unavailable as evidence")
        if frame_metadata is not None:
            draft = generate_recipe_draft(generation_settings, segments, observations, context, frame_metadata=frame_metadata)
        else:
            draft = generate_recipe_draft(generation_settings, segments, observations, context)
        sources = source_registry(
            segments,
            observations,
            speech_is_demo=speech_is_demo if transcript is not None else None,
            visual_is_demo=visual_is_demo,
        )
        materialized = validate_and_materialize(draft, sources)
        if visual_unavailable:
            note = ("Frames were sampled without semantic visual analysis; this recipe is based on transcript evidence only."
                    if frames_only else
                    "Visual analysis was unavailable; this recipe is based on transcript evidence only.")
            materialized["description"] = " ".join(filter(None, [materialized.get("description"), note]))
        with factory() as db:
            generation = db.get(RecipeGeneration, generation_id)
            if generation is None or generation.status != "processing":
                return
            job = generation.job
            recipe = Recipe(
                job_id=job.id,
                guest_id=job.upload.guest_id,
                title=context.get("dish_name") or materialized["title"],
                cook_name=context.get("cook_name") or None,
                description=materialized["description"],
                language=context.get("language") or "English",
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
