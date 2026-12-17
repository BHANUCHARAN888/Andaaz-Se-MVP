"""Upload metadata schemas."""

from datetime import datetime
from enum import Enum

from pydantic import Field

from app.schemas.common import ORMModel


class UploadStatusSchema(str, Enum):
    RECEIVED = "received"
    PROCESSING = "processing"
    COMPLETE = "complete"
    FAILED = "failed"


class UploadCreate(ORMModel):
    guest_id: int | None = None
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=120)
    size_bytes: int = Field(ge=0)
    duration_seconds: float | None = Field(default=None, ge=0)
    width_px: int | None = Field(default=None, ge=1)
    height_px: int | None = Field(default=None, ge=1)
    frame_rate: float | None = Field(default=None, ge=0)
    storage_path: str = Field(min_length=1, max_length=1024)


class UploadRead(ORMModel):
    id: str
    guest_id: str | None = Field(default=None, validation_alias="guest_public_id")
    filename: str
    content_type: str
    size_bytes: int
    duration_seconds: float | None
    width_px: int | None
    height_px: int | None
    frame_rate: float | None
    status: UploadStatusSchema
    created_at: datetime
    updated_at: datetime
