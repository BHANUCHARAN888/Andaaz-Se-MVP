"""Offline coverage for frame-only processing and grounded recipes."""
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import cv2
import numpy as np
import pytest
from fastapi import HTTPException

from app.core.config import Settings
from app.models import Job, PipelineRun, Recipe, RecipeGeneration, Transcript, VisualAnalysis
from app.schemas.pipeline import PipelineRead, PipelineRequest
from app.schemas.recipe_generation import RecipeDraft
from app.schemas.visual_analysis import VisualAnalysisRead
from app.services.frame_only_service import FRAMES_ONLY_MODEL_ID, available_frames, require_available_frames
from app.services.recipe_generation_service import RecipeEvidenceError, source_registry, validate_and_materialize
from app.services.visual_analysis_service import validate_visual_analysis_settings, visual_model_id
from app.workers.pipeline import run_pipeline
from tests.test_phase6_readiness import database, QueueRecorder


def image(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, data = cv2.imencode(".jpg", np.zeros((16, 24, 3), dtype=np.uint8))
    assert ok
    path.write_bytes(data.tobytes())
    return path


def settings_for(root):
    return Settings(
        visual_analysis_provider="frames_only", recipe_generation_provider="grounded_local",
        transcription_provider="faster_whisper", frames_dir=root,
        aws_region=None, aws_bedrock_model_id="", aws_recipe_model_id="",
    )


def seed(tmp_path, *, create_frame=True, speech=True):
    engine, factory, ids, _ = database(tmp_path)
    root = tmp_path / "frames"
    frame = root / "job" / "0001.jpg"
    if create_frame:
        image(frame)
    with factory() as db:
        job = db.get(Job, ids["job"])
        job.result = {"audio_extracted": True, "frames": [
            {"timestamp_seconds": 1.0, "path": str(root / "missing.jpg")},
            {"timestamp_seconds": 7.25, "path": str(frame)},
        ]}
        db.add(Transcript(job_id=job.id, status="completed",
                          text="Add 2 cups of rice." if speech else "",
                          segments=[{"text": "Add 2 cups of rice.", "start_seconds": 3.0}] if speech else []))
        db.commit()
    return engine, factory, ids, settings_for(root), frame


def forbid(*args, **kwargs):
    raise AssertionError("External visual providers must not run")


def mark_visual_unavailable(analysis_id, factory, settings):
    with factory() as db:
        analysis = db.get(VisualAnalysis, analysis_id)
        analysis.status = "failed"
        analysis.error_details = "Local visual provider is unavailable."
        db.commit()


def mark_visual_completed(analysis_id, factory, settings):
    with factory() as db:
        analysis = db.get(VisualAnalysis, analysis_id)
        analysis.status = "completed"
        analysis.model_id = "mock-semantic-vision"
        analysis.observations = [{"timestamp_seconds": 1.5, "observation": {
            "action": "stirring", "visible_ingredients": ["rice"], "visual_state": "mixed",
            "visual_evidence": ["rice in a pan"], "confidence": 0.8,
        }}]
        db.commit()


def test_selection_and_reference_validation(tmp_path):
    settings = settings_for(tmp_path / "frames")
    assert validate_visual_analysis_settings(settings) == "frames_only"
    assert visual_model_id(settings, "frames_only") == FRAMES_ONLY_MODEL_ID
    good = image(settings.frames_dir / "a.jpg")
    outside = image(tmp_path / "outside.jpg")
    frames = [
        {"timestamp_seconds": 2.5, "path": str(good)},
        {"timestamp_seconds": 3, "path": str(outside)},
        {"timestamp_seconds": 4, "path": str(settings.frames_dir / "missing.jpg")},
        {"timestamp_seconds": -1, "path": str(good)},
        {"timestamp_seconds": float("nan"), "path": str(good)},
        {"timestamp_seconds": 5, "path": None},
    ]
    assert available_frames(frames, settings.frames_dir) == [
        {"frame_index": 0, "timestamp_seconds": 2.5, "path": str(good.resolve())}
    ]
    with pytest.raises(ValueError, match="No usable sampled frame"):
        require_available_frames(frames[1:], settings.frames_dir)


def test_pipeline_completes_without_semantic_observations(tmp_path, monkeypatch):
    import app.workers.visual_analysis as visual_worker
    import app.workers.recipe_generation as recipe_worker
    engine, factory, ids, settings, frame = seed(tmp_path)
    settings = replace(settings, recipe_generation_provider="demo")
    monkeypatch.setattr(visual_worker, "create_bedrock_runtime_client", forbid)
    monkeypatch.setattr(visual_worker, "OllamaVisionSession", forbid)
    original = recipe_worker.generate_recipe_draft
    captured = {}
    def track(settings, segments, observations, context, **kwargs):
        captured.update(segments=segments, observations=observations, **kwargs)
        return original(settings, segments, observations, context, **kwargs)
    monkeypatch.setattr(recipe_worker, "generate_recipe_draft", track)
    try:
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            completed_run = db.get(PipelineRun, ids["run"])
            assert completed_run.status == "completed"
            from app.api.routes.pipelines import _read
            assert _read(completed_run, db)["partial_completion"] is True
            analysis = db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one()
            assert analysis.status == "completed"
            assert analysis.model_id == FRAMES_ONLY_MODEL_ID
            assert analysis.observations == []
            response = VisualAnalysisRead.model_validate(analysis).model_dump()
            assert response["analysis_mode"] == "frames_only"
            assert response["observations"] == []
            assert response["frame_references"] == [{"frame_index": 1, "timestamp_seconds": 7.25}]
            assert "path" not in response["frame_references"][0]
            recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
            assert db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one().model_id == "grounded-local-v1"
            assert recipe.ingredients == [{"name": "rice", "quantity_text": "2 cups", "quantity_known": True}]
            assert recipe.steps[0].evidence[0].source_reference == "speech:0"
            assert recipe.steps[0].visual_cue is None
        assert captured["observations"] == []
        assert captured["frame_metadata"] == [
            {"frame_index": 1, "timestamp_seconds": 7.25, "path": str(frame.resolve())}
        ]
        assert captured["segments"][0]["text"] == "Add 2 cups of rice."
    finally:
        engine.dispose()


def test_failed_visual_analysis_completes_from_transcript_only(tmp_path, monkeypatch):
    import app.workers.pipeline as pipeline_worker
    engine, factory, ids, settings, _ = seed(tmp_path)
    with factory() as db:
        transcript = db.query(Transcript).filter_by(job_id=ids["job"]).one()
        transcript.segments = [{"text": "Add 2 cups of rice.", "start_seconds": None,
                                "end_seconds": None, "source": "user_provided"}]
        db.commit()
    monkeypatch.setattr(pipeline_worker, "run_visual_analysis", mark_visual_unavailable)
    try:
        run_pipeline(ids["run"], factory, settings)
        from app.api.routes.pipelines import _read
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            response = _read(run, db)
            PipelineRead.model_validate(response)
            analysis = db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one()
            generation = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
            recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
            assert run.status == "completed" and response["partial_completion"] is True
            assert response["visual_analysis_status"] == "failed"
            assert response["visual_analysis_error"] == "Local visual provider is unavailable."
            assert analysis.status == "failed" and generation.model_id == "grounded-local-v1"
            assert "based on transcript evidence only" in recipe.description
            assert recipe.ingredients == [{"name": "rice", "quantity_text": "2 cups", "quantity_known": True}]
            assert recipe.steps[0].evidence[0].source_reference == "manual:speech:0"
            assert recipe.steps[0].evidence[0].timestamp_seconds is None
            assert recipe.steps[0].visual_cue is None
    finally:
        engine.dispose()


def test_successful_semantic_visual_analysis_still_completes_recipe(tmp_path, monkeypatch):
    import app.workers.pipeline as pipeline_worker
    engine, factory, ids, settings, _ = seed(tmp_path)
    monkeypatch.setattr(pipeline_worker, "run_visual_analysis", mark_visual_completed)
    try:
        run_pipeline(ids["run"], factory, settings)
        from app.api.routes.pipelines import _read
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            response = _read(run, db)
            recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
            assert run.status == "completed" and response["partial_completion"] is False
            assert response["visual_analysis_status"] == "completed"
            assert recipe.steps[0].evidence[0].source_reference == "speech:0"
    finally:
        engine.dispose()


def test_failed_visual_and_insufficient_transcript_fail_recipe_clearly(tmp_path, monkeypatch):
    import app.workers.pipeline as pipeline_worker
    engine, factory, ids, settings, _ = seed(tmp_path)
    with factory() as db:
        transcript = db.query(Transcript).filter_by(job_id=ids["job"]).one()
        transcript.text = "The kitchen is quiet."
        transcript.segments = [{"text": "The kitchen is quiet.", "start_seconds": 1.0}]
        db.commit()
    monkeypatch.setattr(pipeline_worker, "run_visual_analysis", mark_visual_unavailable)
    try:
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            generation = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
            assert run.status == "failed" and run.failed_stage == "recipe_generation"
            assert "Insufficient spoken cooking instructions" in run.error_details
            assert generation.status == "failed"
            assert db.query(Recipe).filter_by(job_id=ids["job"]).count() == 0
    finally:
        engine.dispose()


def test_visual_failure_retry_does_not_duplicate_recipe(tmp_path, monkeypatch):
    import app.workers.pipeline as pipeline_worker
    import app.workers.recipe_generation as recipe_worker
    engine, factory, ids, settings, _ = seed(tmp_path)
    monkeypatch.setattr(pipeline_worker, "run_visual_analysis", mark_visual_unavailable)
    real_generate = pipeline_worker.run_recipe_generation
    calls = {"count": 0}
    def fail_once(generation_id, session_factory, selected_settings):
        calls["count"] += 1
        if calls["count"] == 1:
            recipe_worker._mark_failed(session_factory, generation_id, "temporary local failure")
        else:
            real_generate(generation_id, session_factory, selected_settings)
    monkeypatch.setattr(pipeline_worker, "run_recipe_generation", fail_once)
    try:
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            assert db.get(PipelineRun, ids["run"]).failed_stage == "recipe_generation"
            run = db.get(PipelineRun, ids["run"])
            run.status = "queued"
            db.commit()
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            assert db.get(PipelineRun, ids["run"]).status == "completed"
            assert db.query(Recipe).filter_by(job_id=ids["job"]).count() == 1
            assert db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one().status == "failed"
        assert calls["count"] == 2
    finally:
        engine.dispose()


def test_frame_metadata_never_becomes_semantic_evidence():
    frames = [{"frame_index": 0, "timestamp_seconds": 1.0, "path": "frame.jpg"}]
    sources = source_registry([{"text": "Add salt.", "start_seconds": 0}], frames)
    assert set(sources) == {"speech:0"}
    draft = RecipeDraft.model_validate({"title": "Draft", "steps": [
        {"instruction": "Add salt.", "evidence_refs": ["visual:0"]}
    ]})
    with pytest.raises(RecipeEvidenceError, match="missing"):
        validate_and_materialize(draft, sources)


def test_missing_frames_mark_visual_unavailable_but_reuse_completed_transcript(tmp_path):
    engine, factory, ids, settings, frame = seed(tmp_path, create_frame=False)
    try:
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            assert run.status == "completed" and run.failed_stage is None
            analysis = db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one()
            assert analysis.status == "failed" and "No usable sampled frame" in analysis.error_details
            recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
            assert "based on transcript evidence only" in recipe.description
            assert recipe.steps[0].visual_cue is None
    finally:
        engine.dispose()


def test_frames_without_speech_fail_recipe_stage(tmp_path):
    engine, factory, ids, settings, _ = seed(tmp_path, speech=False)
    try:
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            assert run.status == "failed" and run.failed_stage == "recipe_generation"
            assert db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one().status == "completed"
            generation = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
            assert generation.status == "failed" and "No usable spoken" in generation.error_details
            assert db.query(Recipe).filter_by(job_id=ids["job"]).count() == 0
    finally:
        engine.dispose()


def test_completed_frame_stage_reused_without_reanalysis(tmp_path, monkeypatch):
    import app.workers.pipeline as pipeline_worker
    engine, factory, ids, settings, _ = seed(tmp_path)
    try:
        run_pipeline(ids["run"], factory, settings)
        monkeypatch.setattr(pipeline_worker, "run_visual_analysis", forbid)
        monkeypatch.setattr(pipeline_worker, "run_transcription", forbid)
        with factory() as db:
            run = db.get(PipelineRun, ids["run"])
            run.status = "queued"
            db.commit()
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            assert db.get(PipelineRun, ids["run"]).status == "completed"
            assert db.query(Recipe).filter_by(job_id=ids["job"]).count() == 1
    finally:
        engine.dispose()


def test_non_frame_provider_empty_observations_still_rejected(tmp_path):
    from app.api.routes.pipelines import _validate_prerequisites
    engine, factory, ids, settings, _ = seed(tmp_path)
    try:
        with factory() as db:
            db.add(VisualAnalysis(job_id=ids["job"], status="completed", model_id="other", observations=[]))
            db.commit()
            job = db.get(Job, ids["job"])
            with pytest.raises(HTTPException) as error:
                _validate_prerequisites(job, settings, db)
            assert error.value.status_code == 409
    finally:
        engine.dispose()


def test_simulated_transcript_cannot_generate_grounded_recipe(tmp_path):
    engine, factory, ids, settings, _ = seed(tmp_path)
    try:
        with factory() as db:
            db.query(Transcript).filter_by(job_id=ids["job"]).one().detected_languages = [{"demo": True}]
            db.commit()
        run_pipeline(ids["run"], factory, settings)
        with factory() as db:
            assert db.get(PipelineRun, ids["run"]).failed_stage == "recipe_generation"
            generation = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
            assert generation.status == "failed" and "simulated speech" in generation.error_details
            assert db.query(Recipe).filter_by(job_id=ids["job"]).count() == 0
    finally:
        engine.dispose()
