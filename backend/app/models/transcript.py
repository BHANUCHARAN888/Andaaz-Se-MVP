"""Persisted batch transcription result for one processing job."""
from datetime import datetime
from uuid import uuid4
from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database.base import Base

class Transcript(Base):
    __tablename__ = "transcripts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    segments: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    detected_languages: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    requested_language_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    aws_job_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped["Job"] = relationship(back_populates="transcript")

    @property
    def source(self) -> str:
        segments = self.segments or []
        if segments and all(isinstance(s, dict) and s.get("source") == "user_provided" for s in segments):
            return "user_provided"
        if any(isinstance(item, dict) and item.get("demo") is True for item in (self.detected_languages or [])):
            return "demo"
        return "automatic"
