"""Pipeline orchestration request and status response."""
from datetime import datetime
from pydantic import BaseModel, Field
from uuid import UUID
from app.schemas.common import ORMModel

class PipelineRequest(BaseModel):
    guest_id: UUID
    retry: bool = False

class PipelineRead(ORMModel):
    id: str
    job_id: str
    status: str
    stage: str
    failed_stage: str | None
    error_details: str | None
    recipe_id: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
