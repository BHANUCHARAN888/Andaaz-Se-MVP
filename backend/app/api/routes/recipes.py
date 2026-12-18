"""Guest-scoped saved recipe retrieval and deletion."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from uuid import UUID
from sqlalchemy import desc
from sqlalchemy.orm import Session
from app.database.session import get_session
from app.models.guest import Guest
from app.models.recipe import Recipe
from app.schemas.recipe import RecipeRead

router = APIRouter()

class RecipeStepEdit(BaseModel):
    id: str
    instruction: str = Field(min_length=1, max_length=1200)

class RecipeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    steps: list[RecipeStepEdit] | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_nulls(cls, value):
        if isinstance(value, dict):
            for field in ("title", "steps"):
                if field in value and value[field] is None:
                    raise ValueError(f"{field} cannot be null")
        return value

def _owned_recipe(recipe_id: str, guest_id: str, db: Session) -> Recipe:
    try:
        normalized = str(UUID(guest_id))
    except ValueError:
        raise HTTPException(404, "Recipe was not found for this guest") from None
    guest = db.query(Guest).filter(Guest.public_id == normalized).one_or_none()
    if guest is None:
        raise HTTPException(404, "Recipe was not found for this guest")
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id, Recipe.guest_id == guest.id).one_or_none()
    if recipe is None:
        raise HTTPException(404, "Recipe was not found for this guest")
    return recipe

@router.get("/recipes", response_model=list[RecipeRead], tags=["recipes"])
def list_recipes(guest_id: UUID, limit: int = Query(default=25, ge=1, le=100), offset: int = Query(default=0, ge=0), db: Session = Depends(get_session)) -> list[Recipe]:
    guest = db.query(Guest).filter(Guest.public_id == str(guest_id)).one_or_none()
    if guest is None:
        raise HTTPException(404, "Guest was not found")
    return db.query(Recipe).filter(Recipe.guest_id == guest.id).order_by(desc(Recipe.created_at), Recipe.id).offset(offset).limit(limit).all()

@router.get("/recipes/{recipe_id}", response_model=RecipeRead, tags=["recipes"])
def get_recipe(recipe_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> Recipe:
    return _owned_recipe(recipe_id, str(guest_id), db)

@router.patch("/recipes/{recipe_id}", response_model=RecipeRead, tags=["recipes"])
def update_recipe(recipe_id: str, guest_id: UUID, payload: RecipeEdit, db: Session = Depends(get_session)) -> Recipe:
    recipe = _owned_recipe(recipe_id, str(guest_id), db)
    changes = payload.model_dump(exclude_unset=True)
    if "title" in changes:
        recipe.title = changes["title"]
    if "steps" in changes:
        edits = {item["id"]: item["instruction"] for item in changes["steps"]}
        step_ids = {step.id for step in recipe.steps}
        if set(edits) - step_ids:
            raise HTTPException(422, "One or more edited steps do not belong to this recipe")
        for step in recipe.steps:
            if step.id in edits:
                step.instruction = edits[step.id]
    db.commit()
    db.refresh(recipe)
    return recipe

@router.delete("/recipes/{recipe_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["recipes"])
def delete_recipe(recipe_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> Response:
    recipe = _owned_recipe(recipe_id, str(guest_id), db)
    db.delete(recipe)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
