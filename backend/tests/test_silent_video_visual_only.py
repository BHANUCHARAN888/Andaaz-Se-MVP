"""Regression tests for silent cooking videos (visual-only processing) and provider-failure distinction."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import cv2
import httpx
import numpy as np
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.models import Guest, Job, PipelineRun, Recipe, RecipeGeneration, Transcript, Upload, VisualAnalysis
from app.schemas.recipe import RecipeRead
from app.services import ollama_vision_service, whisper_service
from app.services.frame_service import SampledFrame
from app.services.video_service import VideoMetadata
from app.workers import preprocessing as preprocessing_worker
from app.workers import recipe_generation as recipe_worker

VISUAL_OBS = {
    "action": "tossing chopped greens in a cast-iron skillet",
    "visible_ingredients": ["spinach", "garlic"],
    "visual_state": "cast-iron skillet with bright green leaves and golden garlic slices",
    "texture_changes": ["wilting leaves"],
    "visual_evidence": ["green leaves glistening in dark skillet", "sliced garlic cloves"],
    "confidence": 0.85,
    "uncertainty": "Exact amounts are not visible",
}


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((72, 96, 3), dtype=np.uint8)
    image[:] = color
    assert cv2.imwrite(str(path), image)
    return path


def _settings(tmp_path: Path, **overrides) -> Settings:
    defaults = {
        "local_demo_mode": True,
        "database_url": f"sqlite:///{tmp_path / 'silent.sqlite'}",
        "upload_dir": tmp_path / "uploads",
        "audio_dir": tmp_path / "audio",
        "frames_dir": tmp_path / "frames",
        "ollama_min_frame_gap_seconds": 0.0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _mock_ollama(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3-vl:2b"}]})
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps(VISUAL_OBS)}})
        raise AssertionError(f"Unexpected Ollama path {request.url.path}")

    monkeypatch.setattr(
        ollama_vision_service,
        "_create_http_client",
        lambda cfg: httpx.Client(base_url=cfg.ollama_base_url, transport=httpx.MockTransport(handler)),
    )


def test_silent_video_without_audio_stream_completes_visual_only_pipeline(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings)

    def fake_probe(video_path: Path, ffprobe_path: str = "ffprobe") -> VideoMetadata:
        return VideoMetadata(duration_seconds=5.0, width=640, height=360, frame_rate=30.0, has_audio=False)

    def fake_extract_audio(video_path: Path, audio_dir: Path, job_id: str, ffmpeg_path: str = "ffmpeg", has_audio: bool | None = None) -> None:
        return None

    def fake_sample_frames(
        video_path: Path, frame_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120
    ) -> list[SampledFrame]:
        f0 = _write_jpeg(frame_dir / "0000.jpg", (20, 140, 40))
        return [SampledFrame(timestamp_seconds=0.0, path=str(f0))]

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    _mock_ollama(monkeypatch)
    monkeypatch.setitem(sys.modules, "strands", None)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                guest_id = (await client.post("/api/guests", json={})).json()["id"]
                upload = (
                    await client.post(
                        "/api/uploads",
                        data={"guest_id": guest_id},
                        files={"file": ("silent.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
                    )
                ).json()
                job_id = (
                    await client.post("/api/jobs", json={"upload_id": upload["id"], "guest_id": guest_id})
                ).json()["id"]

                for _ in range(40):
                    job_state = (await client.get(f"/api/jobs/{job_id}", params={"guest_id": guest_id})).json()
                    if job_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert job_state["status"] == "completed"
                assert job_state["result"]["audio_extracted"] is False

                pipe_res = await client.post(
                    f"/api/jobs/{job_id}/pipeline",
                    json={"guest_id": guest_id, "dish_name": "Garlic Spinach", "language": "English"},
                )
                assert pipe_res.status_code == 202

                for _ in range(40):
                    pipe_state = (
                        await client.get(f"/api/jobs/{job_id}/pipeline", params={"guest_id": guest_id})
                    ).json()
                    if pipe_state["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.05)
                assert pipe_state["status"] == "completed"
                recipe_id = pipe_state["recipe_id"]
                assert recipe_id

                recipe = (await client.get(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})).json()
                assert recipe["title"] == "Garlic Spinach"
                assert "Visual-only recipe draft" in recipe["description"]
                assert all(item["quantity_text"] == "Ask the cook" and not item["quantity_known"] for item in recipe["ingredients"])
                assert len(recipe["steps"]) >= 1
                assert all(step["spoken_phrase"] is None for step in recipe["steps"])
                assert all(step["visual_cue"] for step in recipe["steps"])
                assert all(ev["evidence_type"] == "visual" for step in recipe["steps"] for ev in step["evidence"])
                RecipeRead.model_validate(recipe)

            with app.state.session_factory() as db:
                assert db.query(Transcript).filter_by(job_id=job_id).one_or_none() is None

    try:
        asyncio.run(flow())
    finally:
        app.state.engine.dispose()


def test_video_with_silent_audio_track_completes_visual_only_pipeline(tmp_path: Path, monkeypatch) -> None:
    whisper_service.clear_whisper_model_cache()
    settings = _settings(tmp_path)
    app = create_app(settings)

    def fake_probe(video_path: Path, ffprobe_path: str = "ffprobe") -> VideoMetadata:
        return VideoMetadata(duration_seconds=4.0, width=640, height=360, frame_rate=30.0, has_audio=True)

    def fake_extract_audio(video_path: Path, audio_dir: Path, job_id: str, ffmpeg_path: str = "ffmpeg", has_audio: bool | None = None) -> Path:
        audio_dir.mkdir(parents=True, exist_ok=True)
        out = audio_dir / f"{job_id}.wav"
        out.write_bytes(b"RIFFsilent")
        return out

    def fake_sample_frames(
        video_path: Path, frame_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120
    ) -> list[SampledFrame]:
        f0 = _write_jpeg(frame_dir / "0000.jpg", (50, 150, 80))
        return [SampledFrame(timestamp_seconds=0.0, path=str(f0))]

    class SilentWhisperModel:
        def transcribe(self, audio_file: str, **kwargs):
            return iter([]), SimpleNamespace(language="en", language_probability=0.5)

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: SilentWhisperModel())
    _mock_ollama(monkeypatch)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                guest_id = (await client.post("/api/guests", json={})).json()["id"]
                upload = (
                    await client.post(
                        "/api/uploads",
                        data={"guest_id": guest_id},
                        files={"file": ("ambient.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
                    )
                ).json()
                job_id = (
                    await client.post("/api/jobs", json={"upload_id": upload["id"], "guest_id": guest_id})
                ).json()["id"]

                for _ in range(40):
                    job_state = (await client.get(f"/api/jobs/{job_id}", params={"guest_id": guest_id})).json()
                    if job_state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)

                assert (
                    await client.post(
                        f"/api/jobs/{job_id}/pipeline",
                        json={"guest_id": guest_id, "dish_name": "Silent Skillet"},
                    )
                ).status_code == 202

                for _ in range(40):
                    pipe_state = (
                        await client.get(f"/api/jobs/{job_id}/pipeline", params={"guest_id": guest_id})
                    ).json()
                    if pipe_state["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.05)
                assert pipe_state["status"] == "completed"

                transcript_body = (
                    await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id})
                ).json()
                assert transcript_body["status"] == "completed"
                assert transcript_body["segments"] == []

                recipe = (
                    await client.get(f"/api/recipes/{pipe_state['recipe_id']}", params={"guest_id": guest_id})
                ).json()
                assert recipe["steps"][0]["spoken_phrase"] is None
                assert "cast-iron skillet" in recipe["steps"][0]["visual_cue"]
                assert all(item["quantity_text"] == "Ask the cook" for item in recipe["ingredients"])

    try:
        asyncio.run(flow())
    finally:
        whisper_service.clear_whisper_model_cache()
        app.state.engine.dispose()


def test_transcription_provider_failure_is_not_treated_as_silent_video(tmp_path: Path, monkeypatch) -> None:
    whisper_service.clear_whisper_model_cache()
    settings = _settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "broken-provider.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFreal")
    frame_path = _write_jpeg(settings.frames_dir / "job-f" / "0000.jpg", (40, 120, 80))

    class BrokenWhisperModel:
        def transcribe(self, audio_file: str, **kwargs):
            raise RuntimeError("whisper provider crash")

    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: BrokenWhisperModel())
    _mock_ollama(monkeypatch)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="speech.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "speech.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "audio_extracted": True,
                        "audio_path": str(audio_path),
                        "frames": [{"timestamp_seconds": 0.0, "path": str(frame_path)}],
                    },
                )
                db.add(job)
                db.commit()
                guest_id, job_id = guest.public_id, job.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                assert (
                    await client.post(f"/api/jobs/{job_id}/pipeline", json={"guest_id": guest_id})
                ).status_code == 202
                for _ in range(40):
                    pipe_state = (
                        await client.get(f"/api/jobs/{job_id}/pipeline", params={"guest_id": guest_id})
                    ).json()
                    if pipe_state["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.05)

                assert pipe_state["status"] == "failed"
                assert pipe_state["failed_stage"] == "transcription"
                assert pipe_state["recipe_id"] is None

                # Standalone recipe generation must also refuse to treat failed transcription as silent.
                assert (
                    await client.post(
                        f"/api/jobs/{job_id}/recipe-generation",
                        params={"guest_id": guest_id},
                        json={},
                    )
                ).status_code == 409

            with app.state.session_factory() as db:
                assert db.query(VisualAnalysis).filter_by(job_id=job_id).one_or_none() is None
                assert db.query(Recipe).filter_by(job_id=job_id).one_or_none() is None

    try:
        asyncio.run(flow())
    finally:
        whisper_service.clear_whisper_model_cache()
        app.state.engine.dispose()


def test_silent_video_without_usable_visual_evidence_fails_cleanly(tmp_path: Path) -> None:
    settings = _settings(tmp_path, visual_analysis_provider="demo")
    app = create_app(settings)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="empty.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "empty.mp4"),
                )
                db.add(upload)
                db.flush()
                job_no_frames = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_extracted": False, "audio_path": None, "frames": []},
                )
                job_empty_obs = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_extracted": False, "audio_path": None, "frames": []},
                )
                job_unusable_obs = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_extracted": False, "audio_path": None, "frames": []},
                )
                db.add_all([job_no_frames, job_empty_obs, job_unusable_obs])
                db.flush()
                db.add(VisualAnalysis(job_id=job_empty_obs.id, status="completed", model_id="mock", observations=[]))
                db.add(
                    VisualAnalysis(
                        job_id=job_unusable_obs.id,
                        status="completed",
                        model_id="mock",
                        observations=[{"timestamp_seconds": 0.0, "observation": {}}],
                    )
                )
                gen = RecipeGeneration(job_id=job_unusable_obs.id, status="queued", model_id="local-demo-recipe-v1")
                db.add(gen)
                db.commit()
                guest_id = guest.public_id
                no_frames_id, empty_obs_id, gen_id = job_no_frames.id, job_empty_obs.id, gen.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                r1 = await client.post(f"/api/jobs/{no_frames_id}/pipeline", json={"guest_id": guest_id})
                assert r1.status_code == 409
                assert "no sampled frames" in r1.json()["detail"].lower()

                r2 = await client.post(f"/api/jobs/{empty_obs_id}/pipeline", json={"guest_id": guest_id})
                assert r2.status_code == 409
                assert "no observations" in r2.json()["detail"].lower()

                r3 = await client.post(
                    f"/api/jobs/{empty_obs_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={},
                )
                assert r3.status_code == 409

            recipe_worker.run_recipe_generation(gen_id, app.state.session_factory, settings)
            with app.state.session_factory() as db:
                failed_gen = db.get(RecipeGeneration, gen_id)
                assert failed_gen is not None and failed_gen.status == "failed"
                assert "No usable spoken or visual evidence" in (failed_gen.error_details or "")

    try:
        asyncio.run(flow())
    finally:
        app.state.engine.dispose()


def test_standalone_recipe_generation_supports_silent_video_and_rejects_untranscribed_audio(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path, visual_analysis_provider="demo")
    app = create_app(settings)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="clip.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "clip.mp4"),
                )
                db.add(upload)
                db.flush()
                job_untranscribed_audio = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_extracted": True, "audio_path": str(tmp_path / "clip.wav"), "frames": []},
                )
                job_no_audio = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_extracted": False, "audio_path": None, "frames": []},
                )
                db.add_all([job_untranscribed_audio, job_no_audio])
                db.flush()
                obs = [{"timestamp_seconds": 1.0, "observation": VISUAL_OBS}]
                db.add(VisualAnalysis(job_id=job_untranscribed_audio.id, status="completed", model_id="mock", observations=obs))
                db.add(VisualAnalysis(job_id=job_no_audio.id, status="completed", model_id="mock", observations=obs))
                db.commit()
                guest_id = guest.public_id
                untranscribed_id, no_audio_id = job_untranscribed_audio.id, job_no_audio.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                blocked = await client.post(
                    f"/api/jobs/{untranscribed_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={},
                )
                assert blocked.status_code == 409

                allowed = await client.post(
                    f"/api/jobs/{no_audio_id}/recipe-generation",
                    params={"guest_id": guest_id},
                    json={},
                )
                assert allowed.status_code == 202
                for _ in range(40):
                    state = (
                        await client.get(
                            f"/api/jobs/{no_audio_id}/recipe-generation", params={"guest_id": guest_id}
                        )
                    ).json()
                    if state["status"] in {"completed", "failed"}:
                        break
                    await asyncio.sleep(0.05)
                assert state["status"] == "completed"
                assert state["recipe"]["steps"][0]["spoken_phrase"] is None
                assert all(item["quantity_text"] == "Ask the cook" for item in state["recipe"]["ingredients"])

    try:
        asyncio.run(flow())
    finally:
        app.state.engine.dispose()
