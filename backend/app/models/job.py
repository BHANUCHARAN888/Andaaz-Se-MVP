"""Processing job metadata."""

from datetime import datetime
from enum import Enum
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class JobStatus(str, Enum):
    UPLOADED = "uploaded"
    QUEUED = "queued"
    EXTRACTING_AUDIO = "extracting_audio"
    SAMPLING_FRAMES = "sampling_frames"
    READY_FOR_TRANSCRIPTION = "ready_for_transcription"
    COMPLETED = "completed"
    FAILED = "failed"
    # Legacy Phase 1 values remain readable.
    RUNNING = "running"
    COMPLETE = "complete"


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    upload_id: Mapped[str] = mapped_column(ForeignKey("uploads.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        String(40), default=JobStatus.QUEUED.value, nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    upload: Mapped["Upload"] = relationship(back_populates="jobs")
    recipe: Mapped["Recipe | None"] = relationship(back_populates="job", uselist=False)
    transcript: Mapped["Transcript | None"] = relationship(back_populates="job", uselist=False, cascade="all, delete-orphan")
    visual_analysis: Mapped["VisualAnalysis | None"] = relationship(back_populates="job", uselist=False, cascade="all, delete-orphan")

    @property
    def guest_id(self) -> str | None:
        return self.upload.guest.public_id if self.upload and self.upload.guest else None
