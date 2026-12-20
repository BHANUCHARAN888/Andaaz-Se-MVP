"""Pipeline orchestration request and status response."""
from datetime import datetime
from pydantic import BaseModel, Field
from uuid import UUID
from typing import Literal
from app.schemas.common import ORMModel

class PipelineRequest(BaseModel):
    guest_id: UUID
    retry: bool = False
    dish_name: str | None = Field(default=None, max_length=80)
    cook_name: str | None = Field(default=None, max_length=80)
    language: Literal["English", "Hindi", "Telugu"] = "English"

class PipelineRead(ORMModel):
    id: str
    job_id: str
    status: str
    stage: str
    failed_stage: str | None
    error_details: str | None
    visual_analysis_status: str | None = None
    visual_analysis_error: str | None = None
    visual_analysis_mode: str | None = None
    partial_completion: bool = False
    recipe_id: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
