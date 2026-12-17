"""Recipe and recipe-step schemas."""

from datetime import datetime

from pydantic import Field

from app.schemas.common import ORMModel
from app.schemas.evidence import EvidenceCreate, EvidenceRead


class RecipeStepCreate(ORMModel):
    position: int = Field(ge=1)
    instruction: str = Field(min_length=1)
    timestamp_seconds: float | None = Field(default=None, ge=0)
    evidence: list[EvidenceCreate] = Field(default_factory=list)


class RecipeStepRead(ORMModel):
    id: str
    recipe_id: str
    position: int
    instruction: str
    timestamp_seconds: float | None
    spoken_phrase: str | None = None
    visual_cue: str | None = None
    confidence: float | None = None
    uncertainty: str | None = None
    created_at: datetime
    evidence: list[EvidenceRead] = Field(default_factory=list)


class RecipeCreate(ORMModel):
    job_id: str | None = None
    guest_id: int | None = None
    title: str = Field(min_length=1, max_length=200)
    cook_name: str | None = Field(default=None, max_length=120)
    description: str | None = None
    language: str = Field(default="English", max_length=40)
    steps: list[RecipeStepCreate] = Field(default_factory=list)


class IngredientRead(ORMModel):
    name: str
    quantity_text: str
    quantity_known: bool


class RecipeRead(ORMModel):
    id: str
    job_id: str | None
    guest_id: str | None = Field(default=None, validation_alias="guest_public_id")
    title: str
    cook_name: str | None
    description: str | None
    language: str
    ingredients: list[IngredientRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    steps: list[RecipeStepRead] = Field(default_factory=list)
