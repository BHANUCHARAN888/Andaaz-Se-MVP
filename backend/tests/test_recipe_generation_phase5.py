"""Mocked Strands recipe generation and evidence-grounding tests."""
from pathlib import Path
from uuid import UUID
from types import SimpleNamespace
from fastapi import HTTPException, Request
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import pytest
from app.core.config import Settings
from app.database.base import Base
from app.models import Guest, Job, Upload, Transcript, VisualAnalysis, RecipeGeneration, Recipe
from app.schemas.recipe_generation import RecipeDraft
from app.services.recipe_generation_service import RecipeEvidenceError, source_registry, validate_and_materialize
from app.workers.recipe_generation import run_recipe_generation
from app.api.routes.recipe_generations import start_recipe_generation, get_recipe_generation
from app.schemas.recipe_generation import RecipeGenerationRequest

def evidence():
    segments = [
        {"text": "Gajar ko kadukas karenge", "start_seconds": 1.25, "end_seconds": 2.0, "confidence": .91, "language_code": "hi-IN"},
        {"text": "thoda sa ghee", "start_seconds": 3.5, "end_seconds": 4.0, "confidence": .8, "language_code": "hi-IN"},
        {"text": "Ab doodh daalenge", "start_seconds": 9.0, "end_seconds": 9.5, "confidence": .95, "language_code": "hi-IN"},
    ]
    observations = [{"timestamp_seconds": 8.0, "frame_path": "frame.jpg", "observation": {"action": "adding milk", "visible_ingredients": ["milk", "carrot"], "visual_state": "carrots look softened and glossy", "visual_evidence": ["glossy carrot strands"], "confidence": .88, "uncertainty": "Milk amount is not visible"}}]
    return segments, observations

def draft():
    return RecipeDraft.model_validate({"title": "Gajar ka halwa", "description": "A family method.", "ingredients": [
        {"name": "carrot", "quantity_text": "2 cups", "evidence_refs": ["speech:0", "visual:0"]},
        {"name": "ghee", "quantity_text": "thoda sa", "evidence_refs": ["speech:1"]},
        {"name": "milk", "quantity_text": None, "evidence_refs": ["visual:0"]}], "steps": [
        {"instruction": "Grate the carrots.", "evidence_refs": ["speech:0"], "confidence": .9},
        {"instruction": "Cook the carrots until glossy, then add milk.", "evidence_refs": ["speech:2", "visual:0"], "confidence": .75, "uncertainty": "Milk amount was not stated."}]})

def test_generation_keeps_exact_multilingual_speech_and_unverifiable_quantity_unknown():
    segments, observations = evidence()
    material = validate_and_materialize(draft(), source_registry(segments, observations))
    assert material["ingredients"][0]["quantity_text"] == "Ask the cook"
    assert material["ingredients"][1]["quantity_text"] == "thoda sa"
    assert material["ingredients"][2]["quantity_text"] == "Ask the cook"
    assert material["steps"][0]["spoken_phrase"] == "Gajar ko kadukas karenge"
    assert material["steps"][1]["spoken_phrase"] == "Ab doodh daalenge"
    assert material["steps"][1]["visual_cue"].startswith("adding milk")
    assert material["steps"][1]["uncertainty"]
    assert material["steps"][1]["timestamp_seconds"] == 8

def test_generation_preserves_conflicting_speech_and_visual_sources_separately():
    segments, observations = evidence()
    material = validate_and_materialize(draft(), source_registry(segments, observations))
    refs = material["steps"][1]["evidence"]
    assert [x["evidence_type"] for x in refs] == ["spoken", "visual"]
    assert [x["source_reference"] for x in refs] == ["speech:2", "visual:0"]

def test_invalid_evidence_reference_is_rejected():
    segments, observations = evidence()
    bad = draft().model_copy(update={"steps": [draft().steps[0].model_copy(update={"evidence_refs": ["speech:99"]})]})
    with pytest.raises(RecipeEvidenceError, match="missing"):
        validate_and_materialize(bad, source_registry(segments, observations))

def test_invented_ingredient_is_rejected():
    segments, observations = evidence()
    bad = draft().model_copy(update={"ingredients": [draft().ingredients[0].model_copy(update={"name": "almond"})]})
    with pytest.raises(RecipeEvidenceError, match="not present"):
        validate_and_materialize(bad, source_registry(segments, observations))

def test_schema_rejects_malformed_agent_output():
    with pytest.raises(Exception):
        RecipeDraft.model_validate({"title": "", "steps": [], "ingredients": [], "unexpected": True})

def _database(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'phase5.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        guest = Guest(); db.add(guest); db.flush()
        upload = Upload(guest_id=guest.id, filename="family.mp4", content_type="video/mp4", size_bytes=10, storage_path=str(tmp_path / "family.mp4")); db.add(upload); db.flush()
        job = Job(upload_id=upload.id, status="completed", result={"frames": []}); db.add(job); db.flush()
        db.add(Transcript(job_id=job.id, status="completed", text="thoda sa", segments=evidence()[0]))
        db.add(VisualAnalysis(job_id=job.id, status="completed", model_id="mock", observations=evidence()[1]))
        generation = RecipeGeneration(job_id=job.id, status="queued", model_id="mock"); db.add(generation); db.commit()
        generation_id, job_id = generation.id, job.id
    return engine, factory, generation_id, job_id

def test_worker_persists_recipe_steps_evidence_and_status(tmp_path, monkeypatch):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        monkeypatch.setattr("app.workers.recipe_generation.generate_recipe_draft", lambda *args: draft())
        run_recipe_generation(generation_id, factory, Settings())
        with factory() as db:
            record = db.get(RecipeGeneration, generation_id)
            recipe = db.query(Recipe).filter_by(job_id=job_id).one()
            assert record.status == "completed"
            assert recipe.ingredients[1]["quantity_text"] == "thoda sa"
            assert len(recipe.steps) == 2
            assert recipe.steps[1].evidence[0].source_reference == "speech:2"
            assert recipe.steps[1].evidence[1].source_reference == "visual:0"
    finally:
        engine.dispose()

def test_worker_failure_is_persisted_and_can_be_retried(tmp_path, monkeypatch):
    engine, factory, generation_id, _ = _database(tmp_path)
    try:
        monkeypatch.setattr("app.workers.recipe_generation.generate_recipe_draft", lambda *args: (_ for _ in ()).throw(ValueError("bad model output")))
        run_recipe_generation(generation_id, factory, Settings())
        with factory() as db:
            record = db.get(RecipeGeneration, generation_id)
            assert record.status == "failed" and "bad model output" in record.error_details
            record.status = "queued"; record.error_details = None; db.commit()
        monkeypatch.setattr("app.workers.recipe_generation.generate_recipe_draft", lambda *args: draft())
        run_recipe_generation(generation_id, factory, Settings())
        with factory() as db:
            assert db.get(RecipeGeneration, generation_id).status == "completed"
            assert db.query(Recipe).filter_by(job_id=_).count() == 1
    finally:
        engine.dispose()

class QueueRecorder:
    def __init__(self): self.tasks = []
    def submit(self, *args): self.tasks.append(args)

def _request(settings, queue):
    app = SimpleNamespace(state=SimpleNamespace(settings=settings, executor=queue, session_factory=None))
    return Request({"type": "http", "method": "POST", "path": "/api/jobs/x/recipe-generation", "headers": [], "app": app})

def test_recipe_api_queues_once_returns_existing_and_gets_persisted_result(tmp_path):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder(); settings = Settings(aws_region="ap-south-1")
        request = _request(settings, queue); request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            db.delete(db.get(RecipeGeneration, generation_id)); db.commit()
            first = start_recipe_generation(job_id, request, RecipeGenerationRequest(), guest_id, db)
            second = start_recipe_generation(job_id, request, RecipeGenerationRequest(), guest_id, db)
            assert first["status"] == "queued" and second["id"] == first["id"]
            assert len(queue.tasks) == 1
            assert get_recipe_generation(job_id, guest_id, db)["id"] == first["id"]
    finally:
        engine.dispose()

def test_recipe_api_rejects_missing_transcript_before_queueing(tmp_path):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder(); request = _request(Settings(aws_region="ap-south-1"), queue)
        request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            from app.models import Transcript
            db.query(Transcript).filter_by(job_id=job_id).one().status = "failed"; db.commit()
            with pytest.raises(HTTPException) as error:
                start_recipe_generation(job_id, request, RecipeGenerationRequest(), guest_id, db)
            assert error.value.status_code == 409 and not queue.tasks
    finally:
        engine.dispose()

def test_recipe_api_rejects_missing_visual_analysis_before_queueing(tmp_path):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder(); request = _request(Settings(aws_region="ap-south-1"), queue)
        request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            from app.models import VisualAnalysis
            db.query(VisualAnalysis).filter_by(job_id=job_id).one().status = "failed"; db.commit()
            with pytest.raises(HTTPException) as error:
                start_recipe_generation(job_id, request, RecipeGenerationRequest(), guest_id, db)
            assert error.value.status_code == 409 and not queue.tasks
    finally:
        engine.dispose()

def test_recipe_api_failed_generation_can_be_retried(tmp_path):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder(); request = _request(Settings(aws_region="ap-south-1"), queue)
        request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            record = db.get(RecipeGeneration, generation_id); record.status = "failed"; record.error_details = "retry me"; db.commit()
            result = start_recipe_generation(job_id, request, RecipeGenerationRequest(retry=True), guest_id, db)
            assert result["status"] == "queued" and result["error_details"] is None
            assert len(queue.tasks) == 1
    finally:
        engine.dispose()


def test_recipe_api_persists_supplied_and_optional_context_and_propagates_to_recipe(tmp_path, monkeypatch):
    import asyncio
    from httpx import ASGITransport, AsyncClient
    from app.main import create_app

    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'context.sqlite'}",
        aws_region="ap-south-1",
    )
    app = create_app(settings)
    monkeypatch.setattr("app.workers.recipe_generation.generate_recipe_draft", lambda *args: draft())

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="halwa.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "halwa.mp4"),
                )
                db.add(upload)
                db.flush()
                job_with_ctx = Job(upload_id=upload.id, status="completed", result={"frames": []})
                job_default = Job(upload_id=upload.id, status="completed", result={"frames": []})
                db.add_all([job_with_ctx, job_default])
                db.flush()
                for job in (job_with_ctx, job_default):
                    db.add(Transcript(job_id=job.id, status="completed", text="thoda sa", segments=evidence()[0]))
                    db.add(VisualAnalysis(job_id=job.id, status="completed", model_id="mock", observations=evidence()[1]))
                db.commit()
                guest_id, job_ctx_id, job_def_id = guest.public_id, job_with_ctx.id, job_default.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                res_ctx = await client.post(
                    f"/api/jobs/{job_ctx_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={"dish_name": "Nani Halwa", "cook_name": "Nani", "language": "Hindi"},
                )
                assert res_ctx.status_code == 202

                res_def = await client.post(
                    f"/api/jobs/{job_def_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={},
                )
                assert res_def.status_code == 202

                for _ in range(40):
                    s1 = (await client.get(f"/api/jobs/{job_ctx_id}/recipe-generation", params={"guest_id": guest_id})).json()
                    s2 = (await client.get(f"/api/jobs/{job_def_id}/recipe-generation", params={"guest_id": guest_id})).json()
                    if s1["status"] == "completed" and s2["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)

            with app.state.session_factory() as db:
                gen_ctx = db.query(RecipeGeneration).filter_by(job_id=job_ctx_id).one()
                assert gen_ctx.context == {"dish_name": "Nani Halwa", "cook_name": "Nani", "language": "Hindi"}
                recipe_ctx = db.query(Recipe).filter_by(job_id=job_ctx_id).one()
                assert recipe_ctx.title == "Nani Halwa"
                assert recipe_ctx.cook_name == "Nani"
                assert recipe_ctx.language == "Hindi"

                gen_def = db.query(RecipeGeneration).filter_by(job_id=job_def_id).one()
                assert gen_def.context == {"dish_name": None, "cook_name": None, "language": "English"}
                recipe_def = db.query(Recipe).filter_by(job_id=job_def_id).one()
                assert recipe_def.title == "Gajar ka halwa"
                assert recipe_def.cook_name is None
                assert recipe_def.language == "English"

    try:
        asyncio.run(exercise())
    finally:
        app.state.engine.dispose()


def test_recipe_api_retry_updates_persisted_context(tmp_path):
    engine, factory, generation_id, job_id = _database(tmp_path)
    try:
        queue = QueueRecorder()
        request = _request(Settings(aws_region="ap-south-1"), queue)
        request.app.state.session_factory = factory
        with factory() as db:
            guest_id = UUID(db.get(Job, job_id).upload.guest.public_id)
            record = db.get(RecipeGeneration, generation_id)
            record.status = "failed"
            record.context = {"dish_name": "Old Dish", "cook_name": "Old Cook", "language": "English"}
            db.commit()

            result = start_recipe_generation(
                job_id,
                request,
                RecipeGenerationRequest(retry=True, dish_name="New Dish", cook_name="Amma", language="Telugu"),
                guest_id,
                db,
            )
            assert result["status"] == "queued"
            db.refresh(record)
            assert record.context == {"dish_name": "New Dish", "cook_name": "Amma", "language": "Telugu"}
    finally:
        engine.dispose()
