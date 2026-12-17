"""Local preprocessing worker. No transcription or recipe generation occurs here."""
from datetime import datetime, timezone
import logging
from pathlib import Path
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.models.job import Job, JobStatus
from app.models.upload import Upload, UploadStatus
from app.services.video_service import probe_video
from app.services.audio_service import extract_audio
from app.services.frame_service import sample_frames
from app.services.errors import public_error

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
        try:
            video=Path(upload.storage_path)
            root=Path(settings.upload_dir).resolve()
            if not video.resolve().is_relative_to(root): raise ValueError("Upload path is outside configured storage")
            metadata=probe_video(video,settings.ffprobe_path)
            upload.duration_seconds=metadata.duration_seconds; upload.width_px=metadata.width; upload.height_px=metadata.height; upload.frame_rate=metadata.frame_rate
            audio=extract_audio(video,Path(settings.audio_dir),job.id,settings.ffmpeg_path)
            _status(job,JobStatus.SAMPLING_FRAMES); db.commit()
            frames=sample_frames(video,Path(settings.frames_dir)/job.id,settings.frame_interval_seconds,settings.max_sampled_frames)
            _status(job,JobStatus.READY_FOR_TRANSCRIPTION); db.commit()
            job.result={"preprocessing_only":True,"audio_extracted":audio is not None,"audio_path":str(audio) if audio else None,"frames":[{"timestamp_seconds":f.timestamp_seconds,"path":f.path} for f in frames],"video":{"duration_seconds":metadata.duration_seconds,"width":metadata.width,"height":metadata.height,"frame_rate":metadata.frame_rate,"has_audio":metadata.has_audio},"notice":"Local media preprocessing complete. No transcription or recipe generation was performed."}
            job.status=JobStatus.COMPLETED.value; upload.status=UploadStatus.COMPLETE; job.completed_at=datetime.now(timezone.utc); db.commit()
        except Exception as exc:
            logger.exception("Local preprocessing failed for job %s", job_id)
            db.rollback()
            job=db.get(Job,job_id); upload=db.get(Upload,job.upload_id) if job else None
            if job:
                job.status=JobStatus.FAILED.value; job.error_message=public_error(str(exc)); job.completed_at=datetime.now(timezone.utc)
            if upload: upload.status=UploadStatus.FAILED
            db.commit()
