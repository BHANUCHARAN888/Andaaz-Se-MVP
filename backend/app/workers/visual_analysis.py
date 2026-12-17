"""Background Bedrock analysis over already-sampled Phase 2 frames."""
from datetime import datetime, timezone
import logging
from pathlib import Path
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.visual_analysis import VisualAnalysis
from app.services.aws_clients import create_bedrock_runtime_client
from app.services.visual_analysis_service import (
    VisualAnalysisError,
    analyze_frame,
    prepare_frame_image,
    select_frames,
    validate_bedrock_settings,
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


def run_visual_analysis(analysis_id: str, session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db:
        analysis = db.get(VisualAnalysis, analysis_id)
        if analysis is None or analysis.status != "queued":
            return
        job = analysis.job
        try:
            validate_bedrock_settings(settings)
            frames = (job.result or {}).get("frames", [])
            if not frames:
                raise VisualAnalysisError("Preprocessed job contains no sampled frames")
            frame_root = Path(settings.frames_dir).resolve()
            for frame in frames:
                source = Path(frame["path"]).resolve()
                if not source.is_relative_to(frame_root) or not source.is_file():
                    raise VisualAnalysisError("A sampled frame is missing or outside configured frame storage")
            selected = select_frames(
                frames,
                max_frames=settings.aws_bedrock_max_frames,
                min_gap_seconds=settings.aws_bedrock_min_frame_gap_seconds,
                duplicate_threshold=settings.aws_bedrock_duplicate_threshold,
            )
            if not selected:
                raise VisualAnalysisError("No valid sampled frames were selected for visual analysis")
            analysis.status = "processing"
            analysis.model_id = settings.aws_bedrock_model_id
            analysis.observations = []
            analysis.error_details = None
            analysis.started_at = _now()
            analysis.updated_at = _now()
            db.commit()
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
                results = list(analysis.observations or [])
                results.append({
                    "timestamp_seconds": timestamp,
                    "frame_path": str(source),
                    "observation": observation.model_dump(),
                })
                analysis.observations = results
                analysis.updated_at = _now()
                db.commit()
            analysis.status = "completed"
            analysis.completed_at = _now()
            analysis.updated_at = _now()
            db.commit()
        except Exception as exc:
            logger.exception("Visual analysis failed for record %s", analysis_id)
            db.rollback()
            _fail(db, analysis_id, public_error(str(exc) or exc.__class__.__name__))
