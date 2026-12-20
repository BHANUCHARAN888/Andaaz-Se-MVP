"""Local preprocessing worker. No transcription or recipe generation occurs here."""
from datetime import datetime, timezone
import logging
from pathlib import Path
from dataclasses import asdict
from tempfile import TemporaryDirectory
from subprocess import TimeoutExpired
from app.services.derived_storage_factory import create_derived_storage, derived_storage_location
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.job import Job, JobStatus
from app.models.upload import Upload, UploadStatus
from app.services.video_service import probe_video
from app.services.audio_service import extract_audio
from app.services.frame_service import sample_frames
from app.services.errors import public_error
from app.services.video_storage import create_video_storage_for_location, storage_location_from_upload

logger = logging.getLogger(__name__)

def _status(job: Job, value: JobStatus) -> None:
    job.status=value.value
    job.updated_at=datetime.now(timezone.utc)

def run_preprocessing(job_id: str, session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db:
        job=db.get(Job,job_id)
        if not job or job.status != JobStatus.QUEUED.value: return
        upload=db.get(Upload,job.upload_id)
        if not upload:
            job.status=JobStatus.FAILED.value; job.error_message="Associated upload is missing"; job.completed_at=datetime.now(timezone.utc); db.commit(); return
        job.started_at=datetime.now(timezone.utc); job.error_message=None; _status(job,JobStatus.EXTRACTING_AUDIO); upload.status=UploadStatus.PROCESSING; db.commit()
        created_artifacts = []
        artifact_storage = None
        created_collection = None
        publishing_result = False
        try:
            location = storage_location_from_upload(upload)
            storage = create_video_storage_for_location(settings, location)
            with storage.resolve(location) as video:
                metadata=probe_video(video,settings.ffprobe_path)
                upload.duration_seconds=metadata.duration_seconds; upload.width_px=metadata.width; upload.height_px=metadata.height; upload.frame_rate=metadata.frame_rate
                artifacts = artifact_storage = create_derived_storage(settings)
                # Working files belong to this attempt; durable references are
                # published only after the artifact writes complete.
                with TemporaryDirectory(prefix="andaaz-preprocess-") as working:
                    work = Path(working)
                    audio = extract_audio(video, work / "audio", job.id, settings.ffmpeg_path, metadata.has_audio)
                    audio_artifact = artifacts.store_audio(audio) if audio is not None else None
                    if audio_artifact:
                        created_artifacts.append(audio_artifact.artifact_id)
                    _status(job,JobStatus.SAMPLING_FRAMES); db.commit()
                    frames = sample_frames(video, work / "frames", settings.frame_interval_seconds, settings.max_sampled_frames)
                    frame_artifacts = artifacts.store_frames((Path(f.path), f.timestamp_seconds) for f in frames)
                    created_artifacts.extend(f.artifact_id for f in frame_artifacts)
                    if frame_artifacts:
                        created_collection = frame_artifacts[0].collection_id
                _status(job,JobStatus.READY_FOR_TRANSCRIPTION); db.commit()
                job.result={"preprocessing_only":True,"audio_extracted":audio_artifact is not None,
                    "derived_storage":derived_storage_location(settings),
                    "audio_artifact":asdict(audio_artifact) if audio_artifact else None,
                    "frames":[asdict(f) for f in frame_artifacts],
                    "video":{"duration_seconds":metadata.duration_seconds,"width":metadata.width,"height":metadata.height,"frame_rate":metadata.frame_rate,"has_audio":metadata.has_audio},
                    "notice":"Local media preprocessing complete. No transcription or recipe generation was performed."}
                job.status=JobStatus.COMPLETED.value; upload.status=UploadStatus.COMPLETE; job.completed_at=datetime.now(timezone.utc)
                publishing_result = True
                db.commit()
        except Exception as exc:
            logger.exception("Local preprocessing failed for job %s", job_id)
            # Only compensate artifacts created by this attempt, and only
            # before a result commit has been attempted.
            if artifact_storage is not None and not publishing_result:
                if created_collection and hasattr(artifact_storage, "delete_collection"):
                    try:
                        artifact_storage.delete_collection(created_collection)
                        frame_ids = {f.artifact_id for f in frame_artifacts}
                        created_artifacts = [i for i in created_artifacts if i not in frame_ids]
                    except Exception:
                        logger.exception("Could not remove unpublished artifact collection")
                for artifact_id in created_artifacts:
                    try:
                        artifact_storage.delete(artifact_id)
                    except Exception:
                        logger.exception("Could not remove an unpublished artifact")
            db.rollback()
            # FFmpeg/ffprobe timeouts are local preprocessing failures. Their
            # partial outputs are compensated above, so a bounded retry is
            # safe; provider calls and ambiguous remote errors are not marked
            # retryable here.
            if isinstance(exc, TimeoutExpired):
                from app.services.durable_work import RetryableWorkError
                raise RetryableWorkError("Local video preprocessing timed out; a bounded retry is scheduled.") from exc
            job=db.get(Job,job_id); upload=db.get(Upload,job.upload_id) if job else None
            if job:
                job.status=JobStatus.FAILED.value; job.error_message=public_error(str(exc)); job.completed_at=datetime.now(timezone.utc)
            if upload: upload.status=UploadStatus.FAILED
            db.commit()
