"""Run existing preprocessing-analysis-generation workers in prerequisite order."""
from datetime import datetime, timezone
import logging
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.job import Job
from app.models.pipeline_run import PipelineRun
from app.models.transcript import Transcript
from app.models.visual_analysis import VisualAnalysis
from app.models.recipe_generation import RecipeGeneration
from app.models.recipe import Recipe
from app.services.demo_service import DEMO_RECIPE_MODEL_ID, DEMO_VISUAL_MODEL_ID
from app.services.errors import public_error
from app.services.visual_analysis_service import resolve_visual_analysis_provider
from app.workers.transcription import run_transcription
from app.workers.visual_analysis import run_visual_analysis
from app.workers.recipe_generation import run_recipe_generation

logger = logging.getLogger(__name__)

def _now():
    return datetime.now(timezone.utc)


def _has_extractable_audio(job: Job) -> bool:
    result = job.result or {}
    return bool(result.get("audio_path") or result.get("audio_extracted"))

def _set_stage(factory: sessionmaker[Session], run_id: str, stage: str) -> None:
    with factory() as db:
        run = db.get(PipelineRun, run_id)
        if run:
            run.stage = stage
            run.updated_at = _now()
            db.commit()

def _prepare_record(factory: sessionmaker[Session], run_id: str, stage: str, settings: Settings):
    with factory() as db:
        run = db.get(PipelineRun, run_id)
        if run is None:
            raise RuntimeError("Pipeline record was not found")
        job = db.get(Job, run.job_id)
        if job is None:
            raise RuntimeError("Processing job was not found")
        if stage == "transcription":
            record = db.query(Transcript).filter_by(job_id=job.id).one_or_none()
            if record is None:
                record = Transcript(job_id=job.id, status="queued")
                db.add(record)
            elif record.status == "failed":
                record.status = "queued"; record.text = None; record.segments = None
                record.detected_languages = None; record.aws_job_id = None
                record.error_details = None; record.started_at = None; record.completed_at = None
            elif record.status != "completed" and record.status != "queued":
                raise RuntimeError("Transcription is already active outside this pipeline")
        elif stage == "visual_analysis":
            visual_provider = resolve_visual_analysis_provider(settings)
            visual_model_id = (
                DEMO_VISUAL_MODEL_ID
                if visual_provider == "demo"
                else settings.ollama_vision_model
                if visual_provider == "ollama"
                else settings.aws_bedrock_model_id
            )
            record = db.query(VisualAnalysis).filter_by(job_id=job.id).one_or_none()
            if record is None:
                record = VisualAnalysis(job_id=job.id, status="queued", model_id=visual_model_id)
                db.add(record)
            elif record.status == "failed":
                record.status = "queued"; record.observations = None; record.error_details = None
                record.started_at = None; record.completed_at = None; record.model_id = visual_model_id
            elif record.status != "completed" and record.status != "queued":
                raise RuntimeError("Visual analysis is already active outside this pipeline")
        else:
            recipe_is_demo = settings.resolved_recipe_generation_provider() == "demo"
            recipe_model_id = DEMO_RECIPE_MODEL_ID if recipe_is_demo else settings.aws_recipe_model_id
            record = db.query(RecipeGeneration).filter_by(job_id=job.id).one_or_none()
            if record is None:
                if db.query(Recipe).filter_by(job_id=job.id).first():
                    record_status = "completed"
                    run.stage = stage
                    run.updated_at = _now()
                    db.commit()
                    return "", record_status
                record = RecipeGeneration(job_id=job.id, status="queued", model_id=recipe_model_id, context=run.context or {})
                db.add(record)
            elif record.status == "completed" and db.query(Recipe).filter_by(job_id=job.id).first() is None:
                record.status = "failed"
                record.error_details = "The completed generation record has no saved recipe."
            if record is not None and record.status == "failed":
                record.status = "queued"; record.error_details = None
                record.started_at = None; record.completed_at = None; record.model_id = recipe_model_id
                record.context = dict(run.context or {})
            elif record is not None and record.status not in {"completed", "queued"}:
                raise RuntimeError("Recipe generation is already active outside this pipeline")
        run.stage = stage
        run.updated_at = _now()
        db.commit()
        record_id = record.id
        record_status = record.status
    return record_id, record_status

def _stage_status(factory: sessionmaker[Session], stage: str, job_id: str) -> str | None:
    model = {"transcription": Transcript, "visual_analysis": VisualAnalysis, "recipe_generation": RecipeGeneration}[stage]
    with factory() as db:
        item = db.query(model).filter_by(job_id=job_id).one_or_none()
        if stage == "recipe_generation" and item is None and db.query(Recipe).filter_by(job_id=job_id).first():
            return "completed"
        if stage == "recipe_generation" and item is not None and item.status == "completed" and db.query(Recipe).filter_by(job_id=job_id).first() is None:
            return "failed"
        return item.status if item else None

def run_pipeline(run_id: str, factory: sessionmaker[Session], settings: Settings) -> None:
    current_stage = "preparing"
    try:
        with factory() as db:
            run = db.get(PipelineRun, run_id)
            if run is None or run.status != "queued":
                return
            job = db.get(Job, run.job_id)
            if job is None or job.status != "completed":
                raise RuntimeError("Local video preprocessing is not complete")
            run.status = "processing"; run.stage = current_stage
            run.started_at = _now(); run.error_details = None; run.failed_stage = None
            db.commit()

        for current_stage in ("transcription", "visual_analysis", "recipe_generation"):
            if current_stage == "transcription" and not _has_extractable_audio(job):
                continue
            existing_status = _stage_status(factory, current_stage, job.id)
            if existing_status == "completed":
                continue
            record_id, record_status = _prepare_record(factory, run_id, current_stage, settings)
            if record_status == "completed":
                continue
            if current_stage == "transcription":
                run_transcription(record_id, factory, settings)
            elif current_stage == "visual_analysis":
                run_visual_analysis(record_id, factory, settings)
            else:
                run_recipe_generation(record_id, factory, settings)
            outcome = _stage_status(factory, current_stage, job.id)
            if outcome != "completed":
                raise RuntimeError(f"{current_stage} did not complete")

        with factory() as db:
            run = db.get(PipelineRun, run_id)
            if run:
                run.status = "completed"; run.stage = "completed"; run.failed_stage = None
                run.error_details = None; run.completed_at = _now(); run.updated_at = _now()
                db.commit()
    except Exception:
        logger.exception("Pipeline %s failed at %s", run_id, current_stage)
        with factory() as db:
            run = db.get(PipelineRun, run_id)
            if run:
                run.status = "failed"; run.stage = "failed"; run.failed_stage = current_stage
                run.error_details = f"Pipeline failed during {current_stage}. Inspect that stage's status and retry the pipeline."
                run.completed_at = _now(); run.updated_at = _now()
                db.commit()
