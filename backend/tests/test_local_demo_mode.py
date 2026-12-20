"""Tests for complete local demo mode without AWS credentials or external AI calls."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import cv2
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.models import (
    Evidence,
    Guest,
    Job,
    PipelineRun,
    Recipe,
    RecipeGeneration,
    RecipeStep,
    Transcript,
    Upload,
    VisualAnalysis,
)
from app.schemas.recipe import RecipeRead
from app.schemas.transcript import TranscriptRead
from app.schemas.visual_analysis import VisualAnalysisRead
from app.services.demo_service import DEMO_RECIPE_MODEL_ID, DEMO_VISUAL_MODEL_ID
from app.services.frame_service import SampledFrame
from app.services.transcribe_service import (
    TranscriptionConfigurationError,
    validate_transcription_settings,
)
from app.services.video_service import VideoMetadata
from app.services.visual_analysis_service import (
    BedrockConfigurationError,
    validate_bedrock_settings,
)
from app.workers import preprocessing as preprocessing_worker
from app.workers import recipe_generation as recipe_worker
from app.workers import transcription as transcription_worker
from app.workers import visual_analysis as visual_worker


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((72, 96, 3), dtype=np.uint8)
    image[:] = color
    assert cv2.imwrite(str(path), image)
    return path


def _demo_settings(
    tmp_path: Path,
    *,
    transcription_provider: str | None = "demo",
    visual_analysis_provider: str | None = "demo",
) -> Settings:
    return Settings(
        local_demo_mode=True,
        transcription_provider=transcription_provider,
        visual_analysis_provider=visual_analysis_provider,
        database_url=f"sqlite:///{tmp_path / 'demo.sqlite'}",
        upload_dir=tmp_path / "uploads",
        audio_dir=tmp_path / "audio",
        frames_dir=tmp_path / "frames",
        aws_region=None,
        aws_s3_bucket=None,
        aws_bedrock_model_id="",
        aws_recipe_model_id="",
        aws_bedrock_min_frame_gap_seconds=0.0,
    )


def test_aws_configuration_validation_is_skipped_in_demo_mode(tmp_path: Path) -> None:
    demo = _demo_settings(tmp_path, transcription_provider="demo")
    assert validate_transcription_settings(demo) == {"DemoMode": True}
    assert validate_transcription_settings(demo, "hi-IN") == {"LanguageCode": "hi-IN"}
    validate_bedrock_settings(demo)

    whisper_in_demo = _demo_settings(tmp_path, transcription_provider=None, visual_analysis_provider=None)
    assert whisper_in_demo.resolved_transcription_provider() == "faster_whisper"
    assert whisper_in_demo.resolved_visual_analysis_provider() == "ollama"
    assert whisper_in_demo.resolved_recipe_generation_provider() == "demo"
    assert validate_transcription_settings(whisper_in_demo)["provider"] == "faster-whisper"
    validate_bedrock_settings(whisper_in_demo)

    with pytest.raises(TranscriptionConfigurationError, match="Unsupported"):
        validate_transcription_settings(demo, "xx-XX")

    non_demo = Settings(
        local_demo_mode=False,
        aws_region=None,
        aws_s3_bucket=None,
        aws_bedrock_model_id="",
    )
    with pytest.raises(TranscriptionConfigurationError, match="AWS_REGION"):
        validate_transcription_settings(non_demo)
    with pytest.raises(BedrockConfigurationError, match="AWS_REGION"):
        validate_bedrock_settings(non_demo)


def test_demo_transcription_worker_produces_labeled_segments_without_aws(tmp_path: Path, monkeypatch) -> None:
    settings = _demo_settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "job-1.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFdemo")

    def fail_aws(*args, **kwargs):
        raise AssertionError("AWS clients must not be created in local demo mode")

    monkeypatch.setattr(transcription_worker, "create_clients", fail_aws)

    async def seed() -> str:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Demo cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="halwa.mp4",
                    content_type="video/mp4",
                    size_bytes=16,
                    storage_path=str(tmp_path / "halwa.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "audio_path": str(audio_path),
                        "video": {"duration_seconds": 9.0},
                        "frames": [{"timestamp_seconds": 0.0, "path": "unused.jpg"}],
                    },
                )
                db.add(job)
                db.flush()
                transcript = Transcript(job_id=job.id, status="queued", requested_language_code="hi-IN")
                db.add(transcript)
                db.commit()
                return transcript.id

    transcript_id = asyncio.run(seed())
    transcription_worker.run_transcription(transcript_id, app.state.session_factory, settings)

    with app.state.session_factory() as db:
        row = db.get(Transcript, transcript_id)
        assert row is not None
        assert row.status == "completed"
        assert row.aws_job_id is None
        assert "LOCAL DEMO MODE" in (row.text or "")
        assert "not extracted from uploaded audio" in (row.text or "")
        assert row.segments and len(row.segments) == 3
        assert all(seg["start_seconds"] < seg["end_seconds"] <= 9.0 for seg in row.segments)
        assert all(seg["language_code"] == "hi-IN" for seg in row.segments)
        assert all("Demo simulated speech" in seg["text"] for seg in row.segments)
        assert row.detected_languages == [{"language_code": "hi-IN", "confidence": None, "demo": True}]
        validated = TranscriptRead.model_validate(row)
        assert len(validated.segments or []) == 3
    app.state.engine.dispose()


def test_demo_visual_analysis_worker_selects_frames_and_labels_demo_observations(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _demo_settings(tmp_path)
    app = create_app(settings)
    frame0 = _write_jpeg(settings.frames_dir / "job-v" / "0000.jpg", (20, 100, 220))
    frame1_dup = _write_jpeg(settings.frames_dir / "job-v" / "0001.jpg", (20, 100, 220))
    frame2 = _write_jpeg(settings.frames_dir / "job-v" / "0002.jpg", (200, 220, 240))

    def fail_bedrock(*args, **kwargs):
        raise AssertionError("Bedrock client must not be created in local demo mode")

    monkeypatch.setattr(visual_worker, "create_bedrock_runtime_client", fail_bedrock)

    async def seed() -> str:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Demo cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="halwa.mp4",
                    content_type="video/mp4",
                    size_bytes=16,
                    storage_path=str(tmp_path / "halwa.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "frames": [
                            {"timestamp_seconds": 0.0, "path": str(frame0)},
                            {"timestamp_seconds": 2.0, "path": str(frame1_dup)},
                            {"timestamp_seconds": 5.0, "path": str(frame2)},
                        ]
                    },
                )
                db.add(job)
                db.flush()
                analysis = VisualAnalysis(job_id=job.id, status="queued", model_id=DEMO_VISUAL_MODEL_ID)
                db.add(analysis)
                db.commit()
                return analysis.id

    analysis_id = asyncio.run(seed())
    visual_worker.run_visual_analysis(analysis_id, app.state.session_factory, settings)

    with app.state.session_factory() as db:
        row = db.get(VisualAnalysis, analysis_id)
        assert row is not None
        assert row.status == "completed"
        assert row.model_id == DEMO_VISUAL_MODEL_ID
        # Duplicate frame1_dup was deduplicated by select_frames, leaving timestamps 0.0 and 5.0.
        assert row.observations is not None
        assert [obs["timestamp_seconds"] for obs in row.observations] == [0.0, 5.0]
        for obs in row.observations:
            detail = obs["observation"]
            assert "Demo simulated" in detail["action"]
            assert "Simulated local demo observation" in (detail["uncertainty"] or "")
            assert detail["confidence"] is None
        validated = VisualAnalysisRead.model_validate(row)
        assert len(validated.observations or []) == 2
    app.state.engine.dispose()


def test_demo_recipe_generation_validates_evidence_and_persists_to_db(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _demo_settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "job-r.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFdemo")
    frame0 = _write_jpeg(settings.frames_dir / "job-r" / "0000.jpg", (40, 120, 210))
    frame1 = _write_jpeg(settings.frames_dir / "job-r" / "0001.jpg", (210, 220, 230))

    # Ensure strands is never imported/used in demo mode.
    monkeypatch.setitem(sys.modules, "strands", None)
    monkeypatch.setitem(sys.modules, "strands.models", None)

    async def seed() -> tuple[str, str]:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Demo family")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="halwa.mp4",
                    content_type="video/mp4",
                    size_bytes=16,
                    storage_path=str(tmp_path / "halwa.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "audio_path": str(audio_path),
                        "video": {"duration_seconds": 10.0},
                        "frames": [
                            {"timestamp_seconds": 0.0, "path": str(frame0)},
                            {"timestamp_seconds": 5.0, "path": str(frame1)},
                        ],
                    },
                )
                db.add(job)
                db.flush()
                t = Transcript(job_id=job.id, status="queued")
                v = VisualAnalysis(job_id=job.id, status="queued", model_id=DEMO_VISUAL_MODEL_ID)
                g = RecipeGeneration(
                    job_id=job.id,
                    status="queued",
                    model_id=DEMO_RECIPE_MODEL_ID,
                    context={"dish_name": "Nani Gajar Halwa", "cook_name": "Nani", "language": "English"},
                )
                db.add_all([t, v, g])
                db.commit()
                return job.id, t.id, v.id, g.id

    job_id, t_id, v_id, g_id = asyncio.run(seed())
    transcription_worker.run_transcription(t_id, app.state.session_factory, settings)
    visual_worker.run_visual_analysis(v_id, app.state.session_factory, settings)
    recipe_worker.run_recipe_generation(g_id, app.state.session_factory, settings)

    with app.state.session_factory() as db:
        generation = db.get(RecipeGeneration, g_id)
        recipe = db.query(Recipe).filter_by(job_id=job_id).one()
        assert generation is not None and generation.status == "completed"
        assert generation.model_id == DEMO_RECIPE_MODEL_ID
        assert recipe.title == "Nani Gajar Halwa"
        assert recipe.cook_name == "Nani"
        assert "LOCAL DEMO MODE" in (recipe.description or "")
        by_name = {item["name"]: item for item in recipe.ingredients}
        assert by_name["ghee"]["quantity_text"] == "thoda sa"
        assert by_name["ghee"]["quantity_known"] is True
        assert by_name["carrot"]["quantity_text"] == "Ask the cook"
        assert by_name["carrot"]["quantity_known"] is False
        assert len(recipe.steps) >= 2
        assert all(step.evidence for step in recipe.steps)
        assert any(ev.source_reference.startswith("speech:") for step in recipe.steps for ev in step.evidence)
        assert any(ev.source_reference.startswith("visual:") for step in recipe.steps for ev in step.evidence)
        assert db.query(RecipeStep).filter_by(recipe_id=recipe.id).count() == len(recipe.steps)
        assert db.query(Evidence).count() >= len(recipe.steps)
        validated = RecipeRead.model_validate(recipe)
        assert validated.id == recipe.id
    app.state.engine.dispose()


def test_end_to_end_http_pipeline_in_local_demo_mode(tmp_path: Path, monkeypatch) -> None:
    settings = _demo_settings(tmp_path)
    app = create_app(settings)

    def fake_probe(video_path: Path, ffprobe_path: str = "ffprobe") -> VideoMetadata:
        return VideoMetadata(duration_seconds=8.0, width=640, height=360, frame_rate=30.0, has_audio=True)

    def fake_extract_audio(video_path: Path, audio_dir: Path, job_id: str, ffmpeg_path: str = "ffmpeg", has_audio: bool | None = None) -> Path:
        audio_dir.mkdir(parents=True, exist_ok=True)
        out = audio_dir / f"{job_id}.wav"
        out.write_bytes(b"RIFFdemo")
        return out

    def fake_sample_frames(
        video_path: Path, frame_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120
    ) -> list[SampledFrame]:
        f0 = _write_jpeg(frame_dir / "0000.jpg", (10, 80, 190))
        f1 = _write_jpeg(frame_dir / "0001.jpg", (190, 210, 230))
        return [
            SampledFrame(timestamp_seconds=0.0, path=str(f0)),
            SampledFrame(timestamp_seconds=5.0, path=str(f1)),
        ]

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    monkeypatch.setattr(transcription_worker, "create_clients", lambda *a: (_ for _ in ()).throw(AssertionError("no AWS")))
    monkeypatch.setattr(visual_worker, "create_bedrock_runtime_client", lambda *a: (_ for _ in ()).throw(AssertionError("no Bedrock")))
    monkeypatch.setitem(sys.modules, "strands", None)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                guest = (await client.post("/api/guests", json={})).json()
                guest_id = guest["id"]

                upload_res = await client.post(
                    "/api/uploads",
                    data={"guest_id": guest_id},
                    files={"file": ("halwa.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
                )
                assert upload_res.status_code == 201
                upload = upload_res.json()

                job_res = await client.post("/api/jobs", json={"upload_id": upload["id"], "guest_id": guest_id})
                assert job_res.status_code == 202
                job_id = job_res.json()["id"]

                # Wait briefly for executor job completion.
                for _ in range(40):
                    job_state = (await client.get(f"/api/jobs/{job_id}", params={"guest_id": guest_id})).json()
                    if job_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert job_state["status"] == "completed"

                pipe_res = await client.post(
                    f"/api/jobs/{job_id}/pipeline",
                    json={"guest_id": guest_id, "dish_name": "Demo Halwa", "cook_name": "Amma", "language": "English"},
                )
                assert pipe_res.status_code == 202

                for _ in range(40):
                    pipe_state = (
                        await client.get(f"/api/jobs/{job_id}/pipeline", params={"guest_id": guest_id})
                    ).json()
                    if pipe_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert pipe_state["status"] == "completed"
                recipe_id = pipe_state["recipe_id"]
                assert recipe_id

                transcript_res = await client.get(
                    f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id}
                )
                assert transcript_res.status_code == 200
                assert transcript_res.json()["status"] == "completed"
                assert "LOCAL DEMO MODE" in transcript_res.json()["text"]

                visual_res = await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})
                assert visual_res.status_code == 200
                assert visual_res.json()["model_id"] == DEMO_VISUAL_MODEL_ID
                assert "frame_path" not in visual_res.text

                recipe_res = await client.get(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})
                assert recipe_res.status_code == 200
                recipe_body = recipe_res.json()
                assert recipe_body["title"] == "Demo Halwa"
                assert "LOCAL DEMO MODE" in recipe_body["description"]
                assert len(recipe_body["steps"]) >= 2

                patch_res = await client.patch(
                    f"/api/recipes/{recipe_id}",
                    params={"guest_id": guest_id},
                    json={"title": "Edited Demo Halwa"},
                )
                assert patch_res.status_code == 200
                assert patch_res.json()["title"] == "Edited Demo Halwa"

                del_res = await client.delete(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})
                assert del_res.status_code == 204

    asyncio.run(flow())
    app.state.engine.dispose()


def test_individual_stage_routes_work_in_local_demo_mode(tmp_path: Path, monkeypatch) -> None:
    settings = _demo_settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "stage.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFdemo")
    frame0 = _write_jpeg(settings.frames_dir / "stage" / "0000.jpg", (50, 90, 130))

    monkeypatch.setattr(transcription_worker, "create_clients", lambda *a: (_ for _ in ()).throw(AssertionError("no AWS")))
    monkeypatch.setattr(visual_worker, "create_bedrock_runtime_client", lambda *a: (_ for _ in ()).throw(AssertionError("no Bedrock")))
    monkeypatch.setitem(sys.modules, "strands", None)

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Stage cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="stage.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "stage.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "audio_path": str(audio_path),
                        "video": {"duration_seconds": 5.0},
                        "frames": [{"timestamp_seconds": 0.0, "path": str(frame0)}],
                    },
                )
                db.add(job)
                db.commit()
                guest_id, job_id = guest.public_id, job.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                t_res = await client.post(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id}, json={})
                assert t_res.status_code == 202
                v_res = await client.post(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id}, json={})
                assert v_res.status_code == 202

                for _ in range(40):
                    t_state = (await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id})).json()
                    v_state = (await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})).json()
                    if t_state["status"] == "completed" and v_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert t_state["status"] == "completed" and v_state["status"] == "completed"

                g_res = await client.post(
                    f"/api/jobs/{job_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={},
                )
                assert g_res.status_code == 202
                assert g_res.json()["model_id"] == DEMO_RECIPE_MODEL_ID

                for _ in range(40):
                    g_state = (
                        await client.get(f"/api/jobs/{job_id}/recipe-generation", params={"guest_id": guest_id})
                    ).json()
                    if g_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert g_state["status"] == "completed"
                assert g_state["recipe"] is not None
                assert g_state["recipe"]["steps"]

    asyncio.run(exercise())
    app.state.engine.dispose()
