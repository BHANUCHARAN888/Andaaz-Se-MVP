"""Guest schemas."""

from datetime import datetime

from pydantic import Field

from app.schemas.common import ORMModel


class GuestCreate(ORMModel):
    display_name: str | None = Field(default=None, max_length=120)


class GuestRead(GuestCreate):
    id: str = Field(validation_alias="public_id")
    created_at: datetime
