from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models.guest import Guest
from app.models.upload import Upload
from app.models.job import Job
from app.models.transcript import Transcript
from app.models.pipeline_run import PipelineRun
from app.models.recipe import Recipe
from app.models.visual_analysis import VisualAnalysis
from app.models.recipe_generation import RecipeGeneration
from app.workers.pipeline import run_pipeline


@pytest.fixture
def env(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    frame = frames / "frame.jpg"
    frame.write_bytes(b"fixture frame")
    settings = Settings(environment="production", database_url=f"sqlite:///{tmp_path / 'manual.sqlite'}",
                        storage_provider="local", visual_analysis_provider="frames_only",
                        recipe_generation_provider="grounded_local", transcription_provider="faster_whisper",
                        frames_dir=frames, audio_dir=tmp_path / "audio", upload_dir=tmp_path / "uploads")
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    with app.state.session_factory() as db:
        owner, other = Guest(), Guest()
        db.add_all([owner, other])
        db.flush()
        upload = Upload(guest_id=owner.id, filename="test.mp4", content_type="video/mp4",
                        size_bytes=10, storage_path=str(tmp_path / "test.mp4"), duration_seconds=10)
        db.add(upload)
        db.flush()
        job = Job(upload_id=upload.id, status="completed",
                  result={"video": {"duration_seconds": 10}, "audio_extracted": True,
                          "frames": [{"timestamp_seconds": 0.0, "path": str(frame)}]})
        db.add(job)
        db.commit()
        ids = job.id, owner.public_id, other.public_id
    client = TestClient(app)
    try:
        yield app, client, *ids
    finally:
        client.close()
        app.state.engine.dispose()


def submit(env, body, guest=None, job=None):
    _, client, jid, owner, _ = env
    return client.post(f"/api/jobs/{job or jid}/transcription/manual",
                       params={"guest_id": guest or owner}, json=body)


def test_plain_text_and_retrieval(env):
    _, client, jid, owner, _ = env
    text = "  Add 2 cups rice.\nStir the rice.  "
    response = submit(env, {"text": text, "language_code": "en-IN"})
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["source"] == "user_provided" and data["text"] == text
    assert data["requested_language_code"] == "en-IN" and data["detected_languages"] == []
    assert all(s["source"] == "user_provided" and s["confidence"] is None
               and s["start_seconds"] is None and s["end_seconds"] is None for s in data["segments"])
    read = client.get(f"/api/jobs/{jid}/transcription", params={"guest_id": owner})
    assert read.status_code == 200 and read.json() == data


def test_timestamped_segments_and_duplicates(env):
    body = {"segments": [{"text": "Add rice.", "start_seconds": 0, "end_seconds": 2},
                         {"text": "Stir.", "start_seconds": 3, "end_seconds": 4}]}
    first = submit(env, body)
    assert first.status_code == 201, first.text
    assert first.json()["segments"][1]["start_seconds"] == 3
    duplicate = submit(env, body)
    assert duplicate.status_code == 200 and duplicate.json()["id"] == first.json()["id"]
    assert submit(env, {"text": "Add salt."}).status_code == 409


@pytest.mark.parametrize("body", [
    {"text": "   "}, {"text": ""}, {"text": "x" * 20001},
    {"segments": [{"text": "x"}] * 201},
    {"segments": [{"text": "x" * 10001}, {"text": "y" * 10000}]},
    {"text": "Add rice.", "segments": [{"text": "Stir."}]},
    {"segments": [{"text": " "}]}, {},
    {"segments": [{"text": "Add rice.", "start_seconds": -1}]},
    {"segments": [{"text": "Add rice.", "start_seconds": True}]},
    {"segments": [{"text": "Add rice.", "start_seconds": "1"}]},
    {"segments": [{"text": "Add rice.", "start_seconds": 3, "end_seconds": 2}]},
    {"segments": [{"text": "Add rice.", "end_seconds": 11}]},
    {"segments": [{"text": "Add rice.", "start_seconds": 3}, {"text": "Stir.", "start_seconds": 1}]},
])
def test_invalid_input(env, body):
    app, _, jid, _, _ = env
    assert submit(env, body).status_code == 422
    with app.state.session_factory() as db:
        assert db.query(Transcript).filter_by(job_id=jid).count() == 0


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_timestamp(env, number):
    _, client, jid, owner, _ = env
    body = '{"segments":[{"text":"Add rice.","start_seconds":' + number + '}]}'
    response = client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                           content=body, headers={"content-type": "application/json"})
    assert response.status_code == 422


def test_ownership_and_missing_job(env):
    _, _, _, _, other = env
    assert submit(env, {"text": "Add rice."}, guest=other).status_code == 404
    assert submit(env, {"text": "Add rice."}, job=str(uuid4())).status_code == 404


@pytest.mark.parametrize("state", ["preprocessing", "pipeline", "automatic", "recipe", "visual", "generation"])
def test_existing_work_is_not_overwritten(env, state):
    app, client, jid, owner, _ = env
    with app.state.session_factory() as db:
        if state == "preprocessing":
            db.get(Job, jid).status = "sampling_frames"
        elif state == "pipeline":
            db.add(PipelineRun(job_id=jid, status="processing"))
        elif state == "automatic":
            db.add(Transcript(job_id=jid, status="completed", text="Original",
                              segments=[{"text": "Original"}]))
        elif state == "recipe":
            db.add(Recipe(job_id=jid, title="Original", ingredients=[]))
        elif state == "visual":
            db.add(VisualAnalysis(job_id=jid, status="completed", model_id="test"))
        else:
            db.add(RecipeGeneration(job_id=jid, status="completed", model_id="test"))
        db.commit()
    assert submit(env, {"text": "Add rice."}).status_code == 409
    if state == "automatic":
        result = client.get(f"/api/jobs/{jid}/transcription", params={"guest_id": owner})
        assert result.json()["source"] == "automatic" and result.json()["text"] == "Original"
    with app.state.session_factory() as db:
        if state == "recipe":
            assert db.query(Recipe).filter_by(job_id=jid).one().title == "Original"


def test_pipeline_reuses_manual_transcript(env, monkeypatch):
    import app.workers.pipeline as pipeline
    app, _, jid, _, _ = env
    def forbidden(*args, **kwargs):
        raise AssertionError("Automatic transcription must not run")
    monkeypatch.setattr(pipeline, "run_transcription", forbidden)
    result = submit(env, {"segments": [
        {"text": "Add 2 cups rice.", "start_seconds": 0, "end_seconds": 2},
        {"text": "Stir the rice.", "start_seconds": 3, "end_seconds": 4}]})
    assert result.status_code == 201
    with app.state.session_factory() as db:
        run = PipelineRun(job_id=jid, status="queued")
        db.add(run)
        db.commit()
        run_id = run.id
    run_pipeline(run_id, app.state.session_factory, app.state.settings)
    with app.state.session_factory() as db:
        run = db.get(PipelineRun, run_id)
        assert run.status == "completed", (run.failed_stage, run.error_details)
        assert db.query(Transcript).filter_by(job_id=jid).one().source == "user_provided"
        assert db.query(Recipe).filter_by(job_id=jid).one().steps
        assert db.query(VisualAnalysis).filter_by(job_id=jid).one().observations == []


def test_duplicate_after_completed_pipeline_is_read_only(env):
    app, _, jid, _, _ = env
    body = {"text": "Add rice."}
    first = submit(env, body)
    assert first.status_code == 201
    with app.state.session_factory() as db:
        db.add(PipelineRun(job_id=jid, status="completed", stage="completed"))
        db.commit()
    duplicate = submit(env, body)
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == first.json()["id"]
    assert submit(env, {"text": "Add salt."}).status_code == 409
