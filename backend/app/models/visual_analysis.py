"""Persisted visual understanding run and frame observations."""
from datetime import datetime
from uuid import uuid4
from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database.base import Base

class VisualAnalysis(Base):
    __tablename__ = "visual_analyses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    observations: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    error_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped["Job"] = relationship(back_populates="visual_analysis")

    @property
    def analysis_mode(self) -> str:
        from app.services.frame_only_service import is_frames_only
        return "frames_only" if is_frames_only(self) else "provider"

    @property
    def frame_references(self) -> list[dict]:
        from app.services.frame_only_service import is_frames_only, sampled_frame_references
        if not is_frames_only(self) or self.job is None:
            return []
        result = self.job.result or {}
        indices = set(result.get("frame_only_indices") or [])
        return [frame for frame in sampled_frame_references(result.get("frames") or [])
                if frame["frame_index"] in indices]
