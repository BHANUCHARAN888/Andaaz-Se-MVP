"""Background Bedrock analysis over already-sampled Phase 2 frames."""
from datetime import datetime, timezone
import logging
from pathlib import Path
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.visual_analysis import VisualAnalysis
from app.services.aws_clients import create_bedrock_runtime_client
from app.services.demo_service import build_demo_visual_observation
from app.services.derived_media import resolve_job_frames
from app.services.ollama_vision_service import OllamaVisionSession
from app.services.visual_analysis_service import (
    VisualAnalysisError,
    analyze_frame,
    prepare_frame_image,
    resolve_visual_analysis_provider,
    select_frames,
    validate_visual_analysis_settings,
    visual_model_id,
)
from app.services.errors import public_error

logger = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc)


def _fail(db: Session, analysis_id: str, message: str) -> None:
    analysis = db.get(VisualAnalysis, analysis_id)
    if analysis:
        analysis.status = "failed"
        analysis.error_details = public_error(message, 2000)
        analysis.completed_at = _now()
        analysis.updated_at = _now()
        db.commit()


def _append_observation(db: Session, analysis: VisualAnalysis, timestamp: float, source: Path, observation) -> None:
    results = list(analysis.observations or [])
    results.append({
        "timestamp_seconds": timestamp,
        "frame_path": str(source),
        "observation": observation.model_dump(),
    })
    analysis.observations = results
    analysis.updated_at = _now()
    db.commit()


def run_visual_analysis(analysis_id: str, session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db:
        analysis = db.get(VisualAnalysis, analysis_id)
        if analysis is None or analysis.status != "queued":
            return
        job = analysis.job
        # Media resolution and inference must not hold a read transaction open.
        db.commit()
        try:
            provider = resolve_visual_analysis_provider(settings)
            validate_visual_analysis_settings(settings)
            with resolve_job_frames(job.result or {}, settings) as frames:
                if provider == "frames_only":
                    available = frames
                    # Store only indices into the existing frame metadata. No semantic
                    # observations are created and the original frame paths remain intact.
                    job.result = {**(job.result or {}), "frame_only_indices": [f["frame_index"] for f in available]}
                    analysis.status = "completed"
                    analysis.model_id = visual_model_id(settings, provider)
                    analysis.observations = []
                    analysis.error_details = None
                    analysis.started_at = _now()
                    analysis.completed_at = _now()
                    analysis.updated_at = _now()
                    db.commit()
                    return
                if len(frames) != len((job.result or {}).get("frames") or []):
                    raise VisualAnalysisError("A sampled frame is missing or outside configured frame storage")
                if provider == "ollama":
                    selected = select_frames(
                        frames,
                        max_frames=settings.ollama_max_frames,
                        min_gap_seconds=settings.ollama_min_frame_gap_seconds,
                        duplicate_threshold=settings.ollama_duplicate_threshold,
                    )
                else:
                    selected = select_frames(
                        frames,
                        max_frames=settings.aws_bedrock_max_frames,
                        min_gap_seconds=settings.aws_bedrock_min_frame_gap_seconds,
                        duplicate_threshold=settings.aws_bedrock_duplicate_threshold,
                    )
                if not selected:
                    raise VisualAnalysisError("No valid sampled frames were selected for visual analysis")
                model_id = visual_model_id(settings, provider)
                analysis.status = "processing"
                analysis.model_id = model_id
                analysis.observations = []
                analysis.error_details = None
                analysis.started_at = _now()
                analysis.updated_at = _now()
                db.commit()
                if provider == "ollama":
                    with OllamaVisionSession(settings) as ollama_session:
                        ollama_session.ensure_model_ready()
                        for frame in selected:
                            source = Path(frame["path"]).resolve()
                            timestamp = float(frame["timestamp_seconds"])
                            observation = ollama_session.analyze_frame(source, timestamp_seconds=timestamp)
                            _append_observation(db, analysis, timestamp, source, observation)
                elif provider == "demo":
                    for index, frame in enumerate(selected):
                        source = Path(frame["path"]).resolve()
                        timestamp = float(frame["timestamp_seconds"])
                        observation = build_demo_visual_observation(timestamp, frame_index=index)
                        _append_observation(db, analysis, timestamp, source, observation)
                else:
                    client = create_bedrock_runtime_client(settings.aws_region)
                    for frame in selected:
                        source = Path(frame["path"]).resolve()
                        timestamp = float(frame["timestamp_seconds"])
                        image_bytes = prepare_frame_image(
                            source,
                            max_dimension=settings.aws_bedrock_max_image_dimension,
                            max_bytes=settings.aws_bedrock_max_image_bytes,
                        )
                        observation = analyze_frame(
                            client,
                            model_id=settings.aws_bedrock_model_id,
                            image_bytes=image_bytes,
                            timestamp_seconds=timestamp,
                        )
                        _append_observation(db, analysis, timestamp, source, observation)
                analysis.status = "completed"
                analysis.completed_at = _now()
                analysis.updated_at = _now()
                db.commit()
        except Exception as exc:
            logger.exception("Visual analysis failed for record %s", analysis_id)
            db.rollback()
            _fail(db, analysis_id, public_error(str(exc) or exc.__class__.__name__))
