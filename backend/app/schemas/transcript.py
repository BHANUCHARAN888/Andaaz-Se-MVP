"""Transcript request and response schemas."""
from datetime import datetime
from pydantic import BaseModel, Field
from app.schemas.common import ORMModel

class TranscriptionRequest(BaseModel):
    language_code: str | None = Field(default=None, description="Optional explicit Transcribe language code")
    retry: bool = False

class TranscriptRead(ORMModel):
    id: str
    job_id: str
    status: str
    text: str | None
    segments: list[dict] | None
    detected_languages: list[dict] | None
    requested_language_code: str | None
    aws_job_id: str | None
    error_details: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
