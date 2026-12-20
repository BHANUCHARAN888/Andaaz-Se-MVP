"""Validation and persistence for user-provided transcript text."""
import math
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.job import Job
from app.models.transcript import Transcript
from app.models.pipeline_run import PipelineRun
from app.models.visual_analysis import VisualAnalysis
from app.models.recipe_generation import RecipeGeneration
from app.models.recipe import Recipe
from app.schemas.transcript import ManualTranscriptRequest


class ManualTranscriptInvalid(ValueError):
    pass


class ManualTranscriptConflict(ValueError):
    pass


def _timestamp(value, duration: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ManualTranscriptInvalid("Timestamps must be finite nonnegative numbers")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ManualTranscriptInvalid("Timestamps must be finite nonnegative numbers") from exc
    if not math.isfinite(value) or value < 0:
        raise ManualTranscriptInvalid("Timestamps must be finite nonnegative numbers")
    if duration is not None and value > duration:
        raise ManualTranscriptInvalid("A timestamp exceeds the video duration")
    return value


def _duration(job: Job) -> float | None:
    value = ((job.result or {}).get("video") or {}).get("duration_seconds")
    if value is None and job.upload is not None:
        value = job.upload.duration_seconds
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def normalize_manual_transcript(payload: ManualTranscriptRequest, job: Job) -> tuple[str, list[dict]]:
    if payload.text is not None:
        text = payload.text
        # Line boundaries provide references without inventing timestamps.
        raw = [{"text": line} for line in text.splitlines() if line.strip()]
    else:
        raw = [segment.model_dump() for segment in (payload.segments or [])]
        text = "\n".join(segment["text"] for segment in raw)
    if not raw or len(raw) > 200:
        raise ManualTranscriptInvalid("Provide between 1 and 200 nonblank transcript segments")
    if len(text) > 20000:
        raise ManualTranscriptInvalid("Transcript must not exceed 20000 characters")
    duration = _duration(job)
    previous_start = previous_end = None
    segments = []
    for item in raw:
        start = _timestamp(item.get("start_seconds"), duration)
        end = _timestamp(item.get("end_seconds"), duration)
        if start is not None and end is not None and end < start:
            raise ManualTranscriptInvalid("A segment end must not precede its start")
        if start is not None and previous_start is not None and start < previous_start:
            raise ManualTranscriptInvalid("Segment start timestamps must be chronological")
        if end is not None and previous_end is not None and end < previous_end:
            raise ManualTranscriptInvalid("Segment end timestamps must be chronological")
        if start is not None:
            previous_start = start
        if end is not None:
            previous_end = end
        segments.append({"text": item["text"], "start_seconds": start, "end_seconds": end,
                         "confidence": None, "language_code": payload.language_code,
                         "source": "user_provided"})
    return text, segments


def save_manual_transcript(db: Session, job: Job, payload: ManualTranscriptRequest) -> tuple[Transcript, bool]:
    """Create once. The caller holds the job's write transaction while checking state."""
    if job.status != "completed":
        raise ManualTranscriptConflict("Local video preprocessing must complete first")
    run = db.query(PipelineRun).filter_by(job_id=job.id).first()
    if run is not None and run.status in ("queued", "processing"):
        raise ManualTranscriptConflict("The processing pipeline is active")
    text, segments = normalize_manual_transcript(payload, job)
    existing = db.query(Transcript).filter_by(job_id=job.id).one_or_none()
    if existing is not None:
        if (existing.status == "completed" and existing.source == "user_provided"
                and existing.text == text and existing.segments == segments
                and existing.requested_language_code == payload.language_code):
            return existing, False
        raise ManualTranscriptConflict("A different or automatic transcript already exists for this job")
    if run is not None:
        raise ManualTranscriptConflict("Manual transcripts must be submitted before pipeline startup")
    for model in (VisualAnalysis, RecipeGeneration, Recipe):
        if db.query(model).filter_by(job_id=job.id).first():
            raise ManualTranscriptConflict("Downstream processing already exists for this job")
    now = datetime.now(timezone.utc)
    transcript = Transcript(job_id=job.id, status="completed", text=text, segments=segments,
                            detected_languages=[], requested_language_code=payload.language_code,
                            started_at=now, completed_at=now, updated_at=now)
    db.add(transcript)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ManualTranscriptConflict("A transcript was created concurrently; reload and try again") from exc
    db.refresh(transcript)
    return transcript, True
