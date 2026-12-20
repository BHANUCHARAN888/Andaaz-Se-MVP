"""Local API-to-pipeline integration with generated media."""
import shutil
import subprocess
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models import Job, PipelineRun, Recipe, RecipeGeneration, Transcript, VisualAnalysis
from app.schemas.recipe_generation import RecipeDraft
from app.workers import pipeline, recipe_generation, transcription, visual_analysis


class QueuedExecutor:
    def __init__(self):
        self.tasks = []

    def submit(self, function, *args):
        self.tasks.append((function, args))

    def run_next(self):
        function, args = self.tasks.pop(0)
        function(*args)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("Local FFmpeg and ffprobe are required")
    path = tmp_path_factory.mktemp("media") / "fixture.mp4"
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=16000", "-t", "2",
                    "-c:v", "mpeg4", "-c:a", "aac", str(path)],
                   check=True, capture_output=True, timeout=30)
    return path.read_bytes()


@pytest.fixture
def local_app(tmp_path, monkeypatch, media):
    settings = Settings(environment="production", database_url=f"sqlite:///{tmp_path / 'integration.sqlite'}",
        storage_provider="local", transcription_provider="faster_whisper",
        visual_analysis_provider="frames_only", recipe_generation_provider="grounded_local",
        upload_dir=tmp_path / "uploads", audio_dir=tmp_path / "audio", frames_dir=tmp_path / "frames",
        frame_interval_seconds=0.5, whisper_local_files_only=True)
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    queue = QueuedExecutor()
    app.state.executor = queue
    calls = {"asr": [], "aws": [], "vision": []}

    def no_aws(*args, **kwargs):
        calls["aws"].append(True)
        raise AssertionError("AWS is disabled")

    def no_vision(*args, **kwargs):
        calls["vision"].append(True)
        raise AssertionError("Semantic vision is disabled")

    def fake_whisper(path, config, **kwargs):
        calls["asr"].append(str(path))
        return {"text": "Add rice.", "segments": [{"text": "Add rice.", "start_seconds": 0.5,
                "end_seconds": 1.0, "confidence": 0.8}],
                "detected_languages": [{"language_code": "en", "provider": "faster-whisper"}]}

    monkeypatch.setattr(transcription, "create_clients", no_aws)
    monkeypatch.setattr(transcription, "transcribe_audio_with_whisper", fake_whisper)
    monkeypatch.setattr(visual_analysis, "create_bedrock_runtime_client", no_aws)
    monkeypatch.setattr(visual_analysis, "OllamaVisionSession", no_vision)
    monkeypatch.setattr(visual_analysis, "analyze_frame", no_vision)
    client = TestClient(app)
    try:
        yield app, client, queue, calls, media
    finally:
        client.close()
        app.state.engine.dispose()


def prepare(local_app):
    app, client, queue, calls, media = local_app
    owner = client.post("/api/guests", json={}).json()["id"]
    other = client.post("/api/guests", json={}).json()["id"]
    upload = client.post("/api/uploads", data={"guest_id": owner},
                         files={"file": ("fixture.mp4", media, "video/mp4")})
    assert upload.status_code == 201
    job = client.post("/api/jobs", json={"upload_id": upload.json()["id"], "guest_id": owner})
    assert job.status_code == 202 and len(queue.tasks) == 1
    jid = job.json()["id"]
    queue.run_next()
    response = client.get(f"/api/jobs/{jid}", params={"guest_id": owner})
    assert response.status_code == 200 and response.json()["status"] == "completed", response.text
    assert response.json()["result"]["audio_extracted"]
    assert response.json()["result"]["frames"]
    return jid, owner, other


def start(local_app, jid, owner, **kwargs):
    _, client, _, _, _ = local_app
    return client.post(f"/api/jobs/{jid}/pipeline", json={"guest_id": owner, **kwargs})


def counts(app, jid):
    with app.state.session_factory() as db:
        return (db.query(Transcript).filter_by(job_id=jid).count(),
                db.query(Recipe).filter_by(job_id=jid).count(),
                db.query(PipelineRun).filter_by(job_id=jid).count())


def test_manual_upload_pipeline_retrieval_and_repeat(local_app, monkeypatch):
    app, client, queue, calls, _ = local_app
    def forbid_transcription(*args, **kwargs):
        calls["asr"].append("unexpected worker")
        raise AssertionError("Manual transcript must be reused")
    monkeypatch.setattr(pipeline, "run_transcription", forbid_transcription)
    jid, owner, other = prepare(local_app)
    manual_url = f"/api/jobs/{jid}/transcription/manual"
    body = {"text": "Add 2 cups rice.\nStir the rice."}
    assert client.post(manual_url, params={"guest_id": other}, json=body).status_code == 404
    submitted = client.post(manual_url, params={"guest_id": owner}, json=body)
    assert submitted.status_code == 201 and submitted.json()["source"] == "user_provided"
    assert start(local_app, jid, other).status_code == 404
    assert start(local_app, jid, owner).status_code == 202
    assert len(queue.tasks) == 1
    queue.run_next()
    result = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner})
    assert result.status_code == 200
    assert result.json()["status"] == "completed", result.json()
    assert result.json()["visual_analysis_status"] == "completed"
    assert result.json()["partial_completion"] is False
    recipe_id = result.json()["recipe_id"]
    assert client.get(f"/api/recipes/{recipe_id}", params={"guest_id": other}).status_code == 404
    recipe = client.get(f"/api/recipes/{recipe_id}", params={"guest_id": owner}).json()
    assert len(recipe["steps"]) == 2
    for index, step in enumerate(recipe["steps"]):
        evidence = step["evidence"]
        assert len(evidence) == 1 and evidence[0]["source_reference"] == f"manual:speech:{index}"
        assert evidence[0]["transcript_source"] == "user_provided"
        assert evidence[0]["timestamp_seconds"] is None and evidence[0]["confidence"] is None
        assert step["timestamp_seconds"] is None and step["visual_cue"] is None
    with app.state.session_factory() as db:
        visual = db.query(VisualAnalysis).filter_by(job_id=jid).one()
        assert visual.observations == []
        assert db.get(Job, jid).result["frame_only_indices"]
    assert start(local_app, jid, owner).json()["recipe_id"] == recipe_id
    assert client.post(manual_url, params={"guest_id": owner}, json=body).status_code == 200
    assert client.post(manual_url, params={"guest_id": owner}, json={"text": "Add salt."}).status_code == 409
    assert counts(app, jid) == (1, 1, 1) and queue.tasks == []
    assert calls == {"asr": [], "aws": [], "vision": []}


def fail_visual(analysis_id, factory, settings):
    with factory() as db:
        analysis = db.get(VisualAnalysis, analysis_id)
        analysis.status = "failed"
        analysis.error_details = "Local visual provider is unavailable."
        analysis.completed_at = pipeline._now()
        db.commit()


def test_visual_failure_uses_only_grounded_transcript_and_reports_partial_completion(local_app, monkeypatch):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    assert client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                       json={"text": "Add 2 cups rice. Stir the rice."}).status_code == 201
    # A demo selection must not turn unavailable vision into simulated recipe content.
    app.state.settings = replace(app.state.settings, recipe_generation_provider="demo")
    monkeypatch.setattr(pipeline, "run_visual_analysis", fail_visual)
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    status = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert status["status"] == "completed" and status["recipe_id"]
    assert status["visual_analysis_status"] == "failed"
    assert status["visual_analysis_error"] == "Local visual provider is unavailable."
    assert status["partial_completion"] is True
    recipe = client.get(f"/api/recipes/{status['recipe_id']}", params={"guest_id": owner}).json()
    assert "Visual analysis was unavailable; this recipe is based on transcript evidence only." in recipe["description"]
    assert [step["instruction"] for step in recipe["steps"]] == ["Add 2 cups rice.", "Stir the rice."]
    assert all(step["visual_cue"] is None for step in recipe["steps"])
    assert all(step["evidence"][0]["source_reference"].startswith("manual:speech:") for step in recipe["steps"])
    with app.state.session_factory() as db:
        generation = db.query(RecipeGeneration).filter_by(job_id=jid).one()
        assert generation.model_id == "grounded-local-v1"
        assert db.query(VisualAnalysis).filter_by(job_id=jid).one().status == "failed"
    assert counts(app, jid) == (1, 1, 1)
    assert calls == {"asr": [], "aws": [], "vision": []}


def test_visual_failure_without_cooking_instructions_fails_clearly(local_app, monkeypatch):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    assert client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                       json={"text": "The kitchen is quiet."}).status_code == 201
    monkeypatch.setattr(pipeline, "run_visual_analysis", fail_visual)
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    status = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert status["status"] == "failed" and status["failed_stage"] == "recipe_generation"
    assert "Insufficient spoken cooking instructions" in status["error_details"]
    assert status["visual_analysis_status"] == "failed"
    assert counts(app, jid) == (1, 0, 1)
    assert calls == {"asr": [], "aws": [], "vision": []}


def test_retry_after_visual_and_recipe_failure_does_not_duplicate_recipe(local_app, monkeypatch):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    assert client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                       json={"text": "Add salt."}).status_code == 201
    app.state.settings = replace(app.state.settings, recipe_generation_provider="demo")
    monkeypatch.setattr(pipeline, "run_visual_analysis", fail_visual)
    original = recipe_generation.generate_recipe_draft
    attempts = {"count": 0}
    def fail_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ValueError("temporary local generation failure")
        return original(*args, **kwargs)
    monkeypatch.setattr(recipe_generation, "generate_recipe_draft", fail_once)
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    failed = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert failed["status"] == "failed" and failed["failed_stage"] == "recipe_generation"
    assert start(local_app, jid, owner, retry=True).status_code == 202
    queue.run_next()
    completed = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert completed["status"] == "completed" and completed["partial_completion"] is True
    assert counts(app, jid) == (1, 1, 1)
    assert attempts["count"] == 2
    assert calls == {"asr": [], "aws": [], "vision": []}


def test_invalid_reference_fails_then_retry_preserves_records(local_app, monkeypatch):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    response = client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                           json={"text": "Add rice."})
    assert response.status_code == 201
    original = recipe_generation.generate_recipe_draft
    def invalid(*args, **kwargs):
        return RecipeDraft.model_validate({"title": "Rice", "steps": [
            {"instruction": "Add rice.", "evidence_refs": ["speech:999"]}]})
    monkeypatch.setattr(recipe_generation, "generate_recipe_draft", invalid)
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    failed = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert failed["status"] == "failed" and failed["failed_stage"] == "recipe_generation"
    assert counts(app, jid) == (1, 0, 1)
    monkeypatch.setattr(recipe_generation, "generate_recipe_draft", original)
    assert start(local_app, jid, owner, retry=True).status_code == 202
    queue.run_next()
    result = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert result["status"] == "completed", result
    assert counts(app, jid) == (1, 1, 1)
    evidence = client.get(f"/api/recipes/{result['recipe_id']}", params={"guest_id": owner}).json()["steps"][0]["evidence"][0]
    assert evidence["source_reference"] == "manual:speech:0" and evidence["content"] == "Add rice."
    assert calls == {"asr": [], "aws": [], "vision": []}


def test_automatic_provider_path_and_manual_conflict(local_app):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    result = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert result["status"] == "completed", result
    assert len(calls["asr"]) == 1 and not calls["aws"] and not calls["vision"]
    transcript = client.get(f"/api/jobs/{jid}/transcription", params={"guest_id": owner}).json()
    assert transcript["source"] == "automatic" and transcript["text"] == "Add rice."
    assert client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                       json={"text": "Add salt."}).status_code == 409
    evidence = client.get(f"/api/recipes/{result['recipe_id']}", params={"guest_id": owner}).json()["steps"][0]["evidence"][0]
    assert evidence["source_reference"] == "speech:0" and evidence["transcript_source"] is None
    assert evidence["timestamp_seconds"] == 0.5 and evidence["confidence"] == 0.8
    assert counts(app, jid) == (1, 1, 1)


def test_automatic_endpoint_precedes_manual_conflict_and_pipeline_reuses(local_app):
    app, client, queue, calls, _ = local_app
    jid, owner, _ = prepare(local_app)
    response = client.post(f"/api/jobs/{jid}/transcription", params={"guest_id": owner}, json={})
    assert response.status_code == 202 and len(queue.tasks) == 1
    queue.run_next()
    original = client.get(f"/api/jobs/{jid}/transcription", params={"guest_id": owner}).json()
    assert original["source"] == "automatic" and len(calls["asr"]) == 1
    conflict = client.post(f"/api/jobs/{jid}/transcription/manual", params={"guest_id": owner},
                           json={"text": "Add salt."})
    assert conflict.status_code == 409
    assert client.get(f"/api/jobs/{jid}/transcription", params={"guest_id": owner}).json() == original
    assert start(local_app, jid, owner).status_code == 202
    queue.run_next()
    result = client.get(f"/api/jobs/{jid}/pipeline", params={"guest_id": owner}).json()
    assert result["status"] == "completed" and len(calls["asr"]) == 1
    assert not calls["aws"] and not calls["vision"] and counts(app, jid) == (1, 1, 1)
