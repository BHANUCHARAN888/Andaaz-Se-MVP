"""Recipe evidence schemas."""

from datetime import datetime
from enum import Enum

from pydantic import Field

from app.schemas.common import ORMModel


class EvidenceTypeSchema(str, Enum):
    SPOKEN = "spoken"
    VISUAL = "visual"


class EvidenceCreate(ORMModel):
    evidence_type: EvidenceTypeSchema
    content: str = Field(min_length=1)
    timestamp_seconds: float | None = Field(default=None, ge=0)


class EvidenceRead(EvidenceCreate):
    id: str
    step_id: str
    source_reference: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    created_at: datetime
