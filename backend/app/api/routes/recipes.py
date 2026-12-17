"""Guest-scoped saved recipe retrieval and deletion."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from uuid import UUID
from sqlalchemy import desc
from sqlalchemy.orm import Session
from app.database.session import get_session
from app.models.guest import Guest
from app.models.recipe import Recipe
from app.schemas.recipe import RecipeRead

router = APIRouter()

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

@router.delete("/recipes/{recipe_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["recipes"])
def delete_recipe(recipe_id: str, guest_id: UUID, db: Session = Depends(get_session)) -> Response:
    recipe = _owned_recipe(recipe_id, str(guest_id), db)
    db.delete(recipe)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
