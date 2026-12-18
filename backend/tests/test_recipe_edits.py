from uuid import UUID

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes.recipes import RecipeEdit, RecipeStepEdit, get_recipe, update_recipe
from app.core.config import Settings
from app.main import create_app
from app.models.guest import Guest
from app.models.recipe import Recipe
from app.models.recipe_step import RecipeStep


def test_guest_can_persist_recipe_edits_and_cannot_edit_foreign_steps(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{tmp_path / 'edits.sqlite'}"))
    try:
        with app.state.engine.begin() as connection:
            from app.database.base import Base
            Base.metadata.create_all(bind=connection)
        with app.state.session_factory() as db:
            guest = Guest(display_name="Family")
            other_guest = Guest(display_name="Other family")
            db.add_all([guest, other_guest])
            db.flush()
            recipe = Recipe(guest_id=guest.id, title="Carrot halwa", ingredients=[])
            recipe.steps = [RecipeStep(position=1, instruction="Cook the carrots.")]
            db.add(recipe)
            db.commit()
            guest_id, other_guest_id, recipe_id, step_id = UUID(guest.public_id), UUID(other_guest.public_id), recipe.id, recipe.steps[0].id

            updated = update_recipe(
                recipe_id,
                guest_id,
                RecipeEdit(title="Nani's gajar ka halwa", steps=[RecipeStepEdit(id=step_id, instruction="Stir until glossy.")]),
                db,
            )
            assert updated.title == "Nani's gajar ka halwa"
            assert updated.steps[0].instruction == "Stir until glossy."
            assert get_recipe(recipe_id, guest_id, db).title == "Nani's gajar ka halwa"
            with pytest.raises(HTTPException) as error:
                update_recipe(recipe_id, guest_id, RecipeEdit(steps=[RecipeStepEdit(id="foreign-step", instruction="Change")]), db)
            assert error.value.status_code == 422
            with pytest.raises(HTTPException) as ownership_error:
                update_recipe(recipe_id, other_guest_id, RecipeEdit(title="Not your recipe"), db)
            assert ownership_error.value.status_code == 404

            for invalid in ({"title": None}, {"steps": None}):
                with pytest.raises(ValidationError):
                    RecipeEdit.model_validate(invalid)
    finally:
        app.state.engine.dispose()
