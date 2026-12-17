"""Job request and response schemas."""
from datetime import datetime
from pydantic import BaseModel
from pydantic import Field
from uuid import UUID
from app.schemas.common import ORMModel

class JobCreate(BaseModel):
    upload_id: str
    guest_id: UUID | None = None

class JobRead(ORMModel):
    id: str
    upload_id: str
    guest_id: str | None = Field(default=None, validation_alias="guest_id")
    status: str
    error_message: str | None
    result: dict | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
