"""Metadata for a cooking video stored outside the database."""

from datetime import datetime
from enum import Enum
from uuid import uuid4

from sqlalchemy import DateTime, Enum as SqlEnum, ForeignKey, Integer, String, Float, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class UploadStatus(str, Enum):
    RECEIVED = "received"
    PROCESSING = "processing"
    COMPLETE = "complete"
    FAILED = "failed"


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    guest_id: Mapped[int | None] = mapped_column(ForeignKey("guests.id"), nullable=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_px: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_px: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frame_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    storage_provider: Mapped[str] = mapped_column(String(16), nullable=False, default="local", server_default="local")
    storage_bucket: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[UploadStatus] = mapped_column(
        SqlEnum(UploadStatus, native_enum=False),
        default=UploadStatus.RECEIVED,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    guest: Mapped["Guest | None"] = relationship(back_populates="uploads")
    jobs: Mapped[list["Job"]] = relationship(back_populates="upload")

    @property
    def guest_public_id(self) -> str | None:
        return self.guest.public_id if self.guest else None
