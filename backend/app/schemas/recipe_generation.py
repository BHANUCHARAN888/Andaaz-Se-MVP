"""Strict agent output and recipe-generation API schemas."""
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from app.schemas.common import ORMModel

class IngredientDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    quantity_text: str | None = Field(default=None, max_length=120)
    evidence_refs: list[str] = Field(default_factory=list, max_length=12)

class StepDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(min_length=1, max_length=1200)
    evidence_refs: list[str] = Field(min_length=1, max_length=20)
    confidence: float | None = Field(default=None, ge=0, le=1)
    uncertainty: str | None = Field(default=None, max_length=1000)

class RecipeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1500)
    ingredients: list[IngredientDraft] = Field(default_factory=list, max_length=80)
    steps: list[StepDraft] = Field(min_length=1, max_length=80)

class RecipeGenerationRequest(BaseModel):
    retry: bool = False
    dish_name: str | None = Field(default=None, max_length=80)
    cook_name: str | None = Field(default=None, max_length=80)
    language: Literal["English", "Hindi", "Telugu"] = "English"

class RecipeGenerationRead(ORMModel):
    id: str
    job_id: str
    status: str
    model_id: str
    error_details: str | None
    recipe: dict | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
