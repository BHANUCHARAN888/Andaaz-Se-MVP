"""Recipe evidence schemas."""

from datetime import datetime
from enum import Enum
import re
from typing import Literal

from pydantic import Field, computed_field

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

    @computed_field
    @property
    def transcript_source(self) -> Literal["user_provided"] | None:
        if self.evidence_type == EvidenceTypeSchema.SPOKEN and re.fullmatch(r"manual:speech:[0-9]+", self.source_reference or ""):
            return "user_provided"
        return None
