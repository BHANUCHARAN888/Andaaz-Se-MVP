"""Background S3 upload, Transcribe polling, and transcript persistence."""
from datetime import datetime, timezone
import json
import logging
from contextlib import ExitStack
from app.services.derived_media import resolve_audio
import time
from uuid import uuid4
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.transcript import Transcript
from app.services.aws_clients import create_clients
from app.services.aws_storage_service import upload_audio
from app.services.demo_service import build_demo_transcription
from app.services.transcribe_service import (
    parse_transcript,
    resolve_transcription_provider,
    start_batch_job,
    validate_transcription_settings,
)
from app.services.whisper_service import transcribe_audio_with_whisper
from app.services.groq_whisper_service import transcribe_audio_with_groq
from app.services.errors import public_error

logger = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc)


def _fail(session: Session, transcript_id: str, message: str) -> None:
    transcript = session.get(Transcript, transcript_id)
    if transcript:
        transcript.status = "failed"
        transcript.error_details = public_error(message, 2000)
        transcript.completed_at = _now()
        transcript.updated_at = _now()
        session.commit()


def _complete_local_transcript(db: Session, transcript: Transcript, result: dict) -> None:
    transcript.text = result["text"]
    transcript.segments = result["segments"]
    transcript.detected_languages = result["detected_languages"]
    transcript.status = "completed"
    transcript.error_details = None
    transcript.completed_at = _now()
    transcript.updated_at = _now()
    db.commit()


def run_transcription(transcript_id: str, session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db, ExitStack() as resources:
        transcript = db.get(Transcript, transcript_id)
        if transcript is None or transcript.status not in {"queued", "failed"}:
            return
        job = transcript.job
        # Release the read transaction before resolving media or calling a provider.
        db.commit()
        try:
            audio_path = resources.enter_context(resolve_audio(job.result or {}, settings))
            language_params = validate_transcription_settings(settings, transcript.requested_language_code)
            provider = resolve_transcription_provider(settings)
            if provider in {"faster_whisper", "groq_whisper", "demo"}:
                transcript.status = "in_progress"
                transcript.aws_job_id = None
                transcript.error_details = None
                transcript.started_at = _now()
                transcript.updated_at = _now()
                db.commit()
                if provider == "faster_whisper":
                    result = transcribe_audio_with_whisper(
                        audio_path,
                        settings,
                        requested_language_code=transcript.requested_language_code,
                    )
                elif provider == "groq_whisper":
                    result = transcribe_audio_with_groq(
                        audio_path, requested_language_code=transcript.requested_language_code,
                    )
                else:
                    result = build_demo_transcription(
                        job.result,
                        requested_language_code=transcript.requested_language_code,
                        configured_language_code=settings.aws_transcribe_language_code,
                    )
                _complete_local_transcript(db, transcript, result)
                return
            transcript.status = "uploading"
            transcript.error_details = None
            transcript.started_at = _now()
            transcript.updated_at = _now()
            db.commit()
            s3_client, transcribe_client = create_clients(settings.aws_region)
            input_key = f"audio/{job.id}/{uuid4().hex}.wav"
            media_uri = upload_audio(s3_client, audio_path, settings.aws_s3_bucket, input_key)
            aws_job_id = f"andaaz-{job.id[:8]}-{uuid4().hex}"
            output_key = f"transcripts/{job.id}/{aws_job_id}.json"
            start_batch_job(
                transcribe_client,
                job_name=aws_job_id,
                media_uri=media_uri,
                bucket=settings.aws_s3_bucket,
                output_key=output_key,
                language_parameters=language_params,
            )
            transcript.aws_job_id = aws_job_id
            transcript.status = "in_progress"
            transcript.updated_at = _now()
            db.commit()
            deadline = time.monotonic() + settings.transcribe_timeout_seconds
            while time.monotonic() < deadline:
                response = transcribe_client.get_transcription_job(TranscriptionJobName=aws_job_id)
                detail = response.get("TranscriptionJob", {})
                aws_status = detail.get("TranscriptionJobStatus")
                if aws_status == "COMPLETED":
                    body = s3_client.get_object(Bucket=settings.aws_s3_bucket, Key=output_key)["Body"].read()
                    result = parse_transcript(json.loads(body.decode("utf-8")), detail)
                    transcript.text = result["text"]
                    transcript.segments = result["segments"]
                    transcript.detected_languages = result["detected_languages"]
                    transcript.status = "completed"
                    transcript.error_details = None
                    transcript.completed_at = _now()
                    transcript.updated_at = _now()
                    db.commit()
                    return
                if aws_status == "FAILED":
                    _fail(db, transcript_id, detail.get("FailureReason") or "Amazon Transcribe job failed")
                    return
                if aws_status not in {"QUEUED", "IN_PROGRESS"}:
                    raise RuntimeError(f"Unexpected Amazon Transcribe job status: {aws_status}")
                time.sleep(min(settings.transcribe_poll_interval_seconds, max(0, deadline - time.monotonic())))
            raise TimeoutError("Amazon Transcribe did not finish before the configured timeout")
        except Exception as exc:
            logger.exception("Transcription failed for record %s", transcript_id)
            db.rollback()
            _fail(db, transcript_id, public_error(str(exc) or exc.__class__.__name__, 2000))
