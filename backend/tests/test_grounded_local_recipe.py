"""Offline tests for the deterministic transcript-grounded provider."""
import sys
import pytest

from app.agents.recipe_agent import generate_recipe_draft
from app.core.config import Settings
from app.schemas.recipe_generation import RecipeDraft
from app.services.grounded_local_recipe import build_grounded_local_recipe
from app.services.recipe_generation_service import (
    RecipeEvidenceError, source_registry, validate_and_materialize,
)


def segments():
    return [
        {"text": "Add salt and stir.", "start_seconds": 12.0},
        {"text": "Welcome to our kitchen.", "start_seconds": 0.0},
        {"text": "Heat 2 tablespoons of olive oil.", "start_seconds": 2.0},
        {"text": "Add 1/2 cup of rice.", "start_seconds": 7.0},
    ]


def test_local_draft_uses_chronological_speech_and_valid_refs(monkeypatch):
    monkeypatch.setitem(sys.modules, "strands", None)
    settings = Settings(recipe_generation_provider="grounded_local", aws_region=None, aws_recipe_model_id="")
    draft = generate_recipe_draft(settings, segments(), [{"observation": {"action": "Invented visual action"}}],
                                  {"dish_name": "Rice"})
    assert draft.title == "Rice"
    assert [s.instruction for s in draft.steps] == [
        "Heat 2 tablespoons of olive oil.", "Add 1/2 cup of rice.", "Add salt and stir.",
    ]
    assert [s.evidence_refs for s in draft.steps] == [["speech:2"], ["speech:3"], ["speech:0"]]
    result = validate_and_materialize(draft, source_registry(segments(), []))
    assert [s["timestamp_seconds"] for s in result["steps"]] == [2.0, 7.0, 12.0]
    assert all(s["visual_cue"] is None for s in result["steps"])


def test_quantities_and_unknowns_are_materialized_from_speech():
    draft = build_grounded_local_recipe(segments())
    result = validate_and_materialize(draft, source_registry(segments(), []))
    assert result["ingredients"] == [
        {"name": "olive oil", "quantity_text": "2 tablespoons", "quantity_known": True},
        {"name": "rice", "quantity_text": "1/2 cup", "quantity_known": True},
        {"name": "salt", "quantity_text": "Ask the cook", "quantity_known": False},
    ]


def test_commentary_and_visuals_do_not_create_ingredients_or_steps():
    speech = [
        {"text": "I never add butter to this dish.", "start_seconds": 0},
        {"text": "Please like and subscribe.", "start_seconds": 1},
        {"text": "Add water.", "start_seconds": 2},
    ]
    draft = build_grounded_local_recipe(speech)
    assert [i.name for i in draft.ingredients] == ["water"]
    assert [s.instruction for s in draft.steps] == ["Add water."]
    assert draft.steps[0].evidence_refs == ["speech:2"]


def test_invalid_references_rejected():
    draft = build_grounded_local_recipe(segments())
    invalid = draft.model_copy(update={"steps": [
        draft.steps[0].model_copy(update={"evidence_refs": ["speech:99"]})
    ]})
    with pytest.raises(RecipeEvidenceError, match="missing"):
        validate_and_materialize(invalid, source_registry(segments(), []))


@pytest.mark.parametrize("speech", [
    [], [{"text": "Welcome to our kitchen."}],
    [{"text": "[Demo simulated speech] Add salt."}],
])
def test_insufficient_or_simulated_speech_fails(speech):
    with pytest.raises(ValueError, match="Insufficient spoken cooking instructions"):
        build_grounded_local_recipe(speech)


def test_conflicting_amounts_are_not_combined():
    speech = [
        {"text": "Add 1 cup of water.", "start_seconds": 0},
        {"text": "Add 2 cups of water.", "start_seconds": 4},
    ]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert result["ingredients"][0]["quantity_text"] == "Ask the cook"
    assert [s.instruction for s in draft.steps] == [x["text"] for x in speech]


def test_long_instructions_fail_instead_of_truncating():
    with pytest.raises(ValueError, match="1200-character"):
        build_grounded_local_recipe([{"text": "Stir " + "x" * 1200}])


def test_existing_demo_provider_unchanged():
    settings = Settings(recipe_generation_provider="demo")
    speech = [{"text": "Add salt.", "start_seconds": 1}]
    draft = generate_recipe_draft(settings, speech, [])
    assert isinstance(draft, RecipeDraft)
    assert draft.steps[0].evidence_refs == ["speech:0"]
    assert "Demo" in draft.steps[0].instruction


def test_local_worker_persists_without_bedrock(tmp_path, monkeypatch):
    from tests.test_recipe_generation_phase5 import _database
    from app.models import Recipe, RecipeGeneration, Transcript
    from app.workers.recipe_generation import run_recipe_generation
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        with factory() as db:
            db.query(Transcript).filter_by(job_id=job_id).one().segments = segments()
            db.commit()
        monkeypatch.setitem(sys.modules, "strands", None)
        run_recipe_generation(generation_id, factory, Settings(
            recipe_generation_provider="grounded_local", aws_region=None, aws_recipe_model_id=""))
        with factory() as db:
            assert db.get(RecipeGeneration, generation_id).status == "completed"
            recipe = db.query(Recipe).filter_by(job_id=job_id).one()
            assert len(recipe.steps) == 3
            assert recipe.steps[0].evidence[0].source_reference == "speech:2"
            assert recipe.ingredients[2]["quantity_text"] == "Ask the cook"
    finally:
        engine.dispose()


def test_local_api_selection_does_not_require_bedrock(tmp_path):
    from tests.test_recipe_generation_phase5 import _database, _request, QueueRecorder
    from app.api.routes.recipe_generations import start_recipe_generation
    from app.schemas.recipe_generation import RecipeGenerationRequest
    from app.models import RecipeGeneration, Job
    from uuid import UUID
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder()
        settings = Settings(recipe_generation_provider="grounded_local", visual_analysis_provider="demo",
                            aws_region=None, aws_recipe_model_id="", aws_bedrock_model_id="")
        request = _request(settings, queue)
        request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            db.delete(db.get(RecipeGeneration, generation_id))
            db.commit()
            response = start_recipe_generation(job_id, request, RecipeGenerationRequest(), guest_id, db)
            assert response["model_id"] == "grounded-local-v1"
            assert len(queue.tasks) == 1
    finally:
        engine.dispose()


def test_spoken_contraction_and_prepared_ingredients():
    speech = [{"text": "Let's add 2 cups of chopped onions.", "start_seconds": 1}]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert draft.steps[0].instruction == speech[0]["text"]
    assert result["ingredients"] == [
        {"name": "onions", "quantity_text": "2 cups", "quantity_known": True}
    ]


def test_local_pipeline_persists_without_aws_configuration(tmp_path, monkeypatch):
    from tests.test_phase6_readiness import database
    from app.models import PipelineRun, Recipe, RecipeGeneration, Transcript
    from app.workers.pipeline import run_pipeline
    engine, factory, ids, _ = database(tmp_path, completed_inputs=True)
    try:
        with factory() as db:
            db.query(Transcript).filter_by(job_id=ids["job"]).one().segments = segments()
            db.commit()
        monkeypatch.setitem(sys.modules, "strands", None)
        settings = Settings(recipe_generation_provider="grounded_local",
                            visual_analysis_provider="demo", aws_region=None, aws_recipe_model_id="")
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            assert db.get(PipelineRun, ids["run"]).status == "completed"
            assert db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one().model_id == "grounded-local-v1"
            assert db.query(Recipe).filter_by(job_id=ids["job"]).one().steps[0].evidence[0].source_reference == "speech:2"
    finally:
        engine.dispose()


@pytest.mark.parametrize("instruction", [
    "First, wash the carrots.",
    "Now add the milk.",
    "Let it cook for some time.",
    "Keep stirring.",
    "After that, add sugar.",
    "Mix everything well.",
    "Cook until it becomes thick.",
    "Then turn off the stove.",
    "Once the oil is hot, add onions.",
    "For the batter, we add 2 cups of milk.",
])
def test_natural_instructions_keep_original_evidence(instruction):
    speech = [{"text": instruction, "start_seconds": 2.5}]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert draft.steps[0].instruction == instruction
    assert draft.steps[0].evidence_refs == ["speech:0"]
    assert result["steps"][0]["evidence"][0]["content"] == instruction
    assert result["steps"][0]["timestamp_seconds"] == 2.5


def test_hinglish_and_english_keep_order_and_manual_provenance():
    speech = [
        {"text": "Phir cheeni milaiye.", "source": "user_provided", "start_seconds": None},
        {"text": "Ab 2 cups doodh daalo.", "source": "user_provided", "start_seconds": None},
        {"text": "Keep stirring.", "source": "user_provided", "start_seconds": None},
    ]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert [step.instruction for step in draft.steps] == [segment["text"] for segment in speech]
    assert [step["evidence"][0]["source_reference"] for step in result["steps"]] == [
        "manual:speech:0", "manual:speech:1", "manual:speech:2"]
    assert all(step["timestamp_seconds"] is None for step in result["steps"])
    assert {"name": "doodh", "quantity_text": "2 cups", "quantity_known": True} in result["ingredients"]


@pytest.mark.parametrize("commentary", [
    "I never add butter.", "Please like and subscribe.", "How much milk should we add?",
    "We talked about how to daalna.", "Add a comment below.", "The milk was lovely.",
])
def test_commentary_does_not_become_instructions(commentary):
    with pytest.raises(ValueError, match="Insufficient spoken cooking instructions"):
        build_grounded_local_recipe([{"text": commentary}])


def test_embedded_instruction_ignores_unrelated_ingredients():
    speech = [{"text": "I like butter in other dishes.", "start_seconds": 0},
              {"text": "Once the oil is hot, add 2 cups of rice.", "start_seconds": 3}]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert [step.evidence_refs for step in draft.steps] == [["speech:1"]]
    assert [item["name"] for item in result["ingredients"]] == ["rice"]


def test_hindi_script_instruction_remains_verbatim():
    speech = [{"text": "अब दूध डालें।", "source": "user_provided"}]
    draft = build_grounded_local_recipe(speech)
    result = validate_and_materialize(draft, source_registry(speech, []))
    assert draft.steps[0].instruction == speech[0]["text"]
    assert result["steps"][0]["evidence"][0]["source_reference"] == "manual:speech:0"
    assert result["steps"][0]["timestamp_seconds"] is None


def test_promotional_clause_after_context_is_not_a_step():
    with pytest.raises(ValueError, match="Insufficient spoken cooking instructions"):
        build_grounded_local_recipe([{"text": "Once the video ends, add a comment."}])
