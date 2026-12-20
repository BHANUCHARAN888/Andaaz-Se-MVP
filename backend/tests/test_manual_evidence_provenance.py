import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models import Guest, Upload, Job, Transcript, PipelineRun, Recipe
from app.schemas.recipe_generation import RecipeDraft
from app.services.recipe_generation_service import (
    RecipeEvidenceError, source_registry, validate_and_materialize,
)
from app.workers.pipeline import run_pipeline


def draft(ref="speech:0"):
    return RecipeDraft.model_validate({
        "title": "Rice", "ingredients": [],
        "steps": [{"instruction": "Add rice.", "evidence_refs": [ref], "confidence": 0.9}],
    })


def test_manual_registry_and_materialization_preserve_original():
    segments = [{"text": "  Add rice.  ", "start_seconds": None, "confidence": 0.9,
                 "source": "user_provided"}]
    registry = source_registry(segments, [], speech_is_demo=True)
    assert registry["speech:0"]["transcript_source"] == "user_provided"
    assert registry["speech:0"]["simulated"] is False
    assert registry["speech:0"]["confidence"] is None
    step = validate_and_materialize(draft(), registry)["steps"][0]
    assert step["confidence"] is None and step["timestamp_seconds"] is None
    assert step["evidence"] == [{"evidence_type": "spoken", "content": "  Add rice.  ",
        "timestamp_seconds": None, "source_reference": "manual:speech:0", "confidence": None}]


@pytest.mark.parametrize("ref", ["speech:99", "manual:speech:0", "visual:0"])
def test_fabricated_references_are_rejected(ref):
    registry = source_registry([{"text": "Add rice.", "source": "user_provided"}], [])
    with pytest.raises(RecipeEvidenceError):
        validate_and_materialize(draft(ref), registry)


def test_automatic_evidence_remains_compatible():
    registry = source_registry([{"text": "Add rice.", "start_seconds": 1.5, "confidence": 0.8}], [])
    evidence = validate_and_materialize(draft(), registry)["steps"][0]["evidence"][0]
    assert evidence["source_reference"] == "speech:0"
    assert evidence["timestamp_seconds"] == 1.5 and evidence["confidence"] == 0.8
    assert "transcript_source" not in registry["speech:0"]


@pytest.mark.parametrize("manual", [True, False])
def test_pipeline_persists_and_api_returns_provenance(tmp_path, monkeypatch, manual):
    import app.workers.pipeline as pipeline
    def forbidden(*args, **kwargs):
        raise AssertionError("Automatic transcription must not run")
    monkeypatch.setattr(pipeline, "run_transcription", forbidden)
    frames = tmp_path / "frames"
    frames.mkdir()
    frame = frames / "sample.jpg"
    frame.write_bytes(b"test frame")
    settings = Settings(environment="production", database_url=f"sqlite:///{tmp_path / 'test.sqlite'}",
        storage_provider="local", transcription_provider="faster_whisper",
        visual_analysis_provider="frames_only", recipe_generation_provider="grounded_local",
        frames_dir=frames, audio_dir=tmp_path / "audio", upload_dir=tmp_path / "uploads")
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    try:
        with app.state.session_factory() as db:
            guest = Guest()
            db.add(guest); db.flush()
            upload = Upload(guest_id=guest.id, filename="test.mp4", content_type="video/mp4",
                            size_bytes=10, storage_path=str(tmp_path / "test.mp4"), duration_seconds=10)
            db.add(upload); db.flush()
            job = Job(upload_id=upload.id, status="completed", result={
                "audio_extracted": True, "video": {"duration_seconds": 10},
                "frames": [{"timestamp_seconds": 0.0, "path": str(frame)}]})
            db.add(job); db.flush()
            jid, owner = job.id, guest.public_id
            if not manual:
                db.add(Transcript(job_id=jid, status="completed", text="Add rice.",
                    segments=[{"text": "Add rice.", "start_seconds": 1.5, "confidence": 0.8}]))
            db.commit()
        client = TestClient(app)
        try:
            if manual:
                result = client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                                     json={"text": "Add rice."})
                assert result.status_code == 201
                assert result.json()["source"] == "user_provided"
            with app.state.session_factory() as db:
                run = PipelineRun(job_id=jid, status="queued")
                db.add(run); db.commit()
                rid = run.id
            run_pipeline(rid, app.state.session_factory, settings)
            with app.state.session_factory() as db:
                assert db.get(PipelineRun, rid).status == "completed"
                recipe = db.query(Recipe).filter_by(job_id=jid).one()
                recipe_id = recipe.id
                evidence = recipe.steps[0].evidence[0]
                assert evidence.source_reference == ("manual:speech:0" if manual else "speech:0")
                assert evidence.timestamp_seconds == (None if manual else 1.5)
                assert evidence.confidence == (None if manual else 0.8)
            response = client.get(f"/api/recipes/{recipe_id}", params={"guest_id": owner})
            assert response.status_code == 200
            evidence = response.json()["steps"][0]["evidence"][0]
            assert evidence["content"] == "Add rice."
            assert evidence["transcript_source"] == ("user_provided" if manual else None)
            assert evidence["timestamp_seconds"] == (None if manual else 1.5)
        finally:
            client.close()
    finally:
        app.state.engine.dispose()
