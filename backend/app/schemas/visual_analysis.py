"""Typed visual observation and analysis API schemas."""
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field
from app.schemas.common import ORMModel

class VisualObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(min_length=1, max_length=500)
    visible_ingredients: list[str] = Field(default_factory=list, max_length=30)
    visual_state: str = Field(min_length=1, max_length=1000)
    texture_changes: list[str] = Field(default_factory=list, max_length=20)
    visual_evidence: list[str] = Field(min_length=1, max_length=20)
    confidence: float | None = Field(default=None, ge=0, le=1)
    uncertainty: str | None = Field(default=None, max_length=1000)

class FrameObservationRead(BaseModel):
    timestamp_seconds: float = Field(ge=0)
    frame_path: str
    observation: VisualObservation

class VisualAnalysisRead(ORMModel):
    id: str
    job_id: str
    status: str
    model_id: str
    observations: list[FrameObservationRead] | None
    error_details: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

class VisualAnalysisRequest(BaseModel):
    retry: bool = False
