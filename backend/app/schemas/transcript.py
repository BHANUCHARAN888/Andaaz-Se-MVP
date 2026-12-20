"""Transcript request and response schemas."""
from datetime import datetime
from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator, model_validator
from app.schemas.common import ORMModel

class TranscriptionRequest(BaseModel):
    language_code: str | None = Field(default=None, description="Optional explicit Transcribe language code")
    retry: bool = False

# Validate timestamp values in the service so non-finite JSON numbers can be
# rejected without echoing them in a JSON error response.
ManualTimestamp = Annotated[Any, WithJsonSchema({"anyOf": [{"type": "number", "minimum": 0}, {"type": "null"}]})]

class ManualTranscriptSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=20000)
    start_seconds: ManualTimestamp = None
    end_seconds: ManualTimestamp = None

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Transcript text must not be blank")
        return value

class ManualTranscriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, min_length=1, max_length=20000)
    segments: list[ManualTranscriptSegment] | None = Field(default=None, min_length=1, max_length=200)
    language_code: str | None = Field(default=None, min_length=2, max_length=16,
                                      pattern=r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$")

    @model_validator(mode="after")
    def exactly_one_input(self):
        if len(self.model_fields_set & {"text", "segments"}) != 1:
            raise ValueError("Provide exactly one of text or segments")
        if self.text is None and self.segments is None:
            raise ValueError("Provide nonblank text or segments")
        if self.text is not None and not self.text.strip():
            raise ValueError("Transcript text must not be blank")
        return self

class TranscriptRead(ORMModel):
    id: str
    job_id: str
    status: str
    source: Literal["user_provided", "automatic", "demo"] = "automatic"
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
