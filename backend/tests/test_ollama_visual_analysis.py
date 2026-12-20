"""Tests for local Ollama vision analysis with independent Faster-Whisper and demo recipe stages."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import cv2
import httpx
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.models import Guest, Job, Recipe, Transcript, Upload, VisualAnalysis
from app.schemas.recipe import RecipeRead
from app.schemas.visual_analysis import VisualAnalysisRead
from app.services import ollama_vision_service, whisper_service
from app.services.frame_service import SampledFrame
from app.services.video_service import VideoMetadata
from app.services.visual_analysis_service import (
    BedrockConfigurationError,
    VisualAnalysisConfigurationError,
    validate_visual_analysis_settings,
)
from app.workers import preprocessing as preprocessing_worker
from app.workers import transcription as transcription_worker
from app.workers import visual_analysis as visual_worker

OLLAMA_OBS_1 = {
    "action": "stirring chopped onions in a metal kadhai with a spatula",
    "visible_ingredients": ["onion", "oil"],
    "visual_state": "stainless steel kadhai with translucent diced onions and pale yellow oil",
    "texture_changes": ["softening edges", "translucent sheen"],
    "visual_evidence": [
        "diced white-pink onion pieces in steel kadhai",
        "wooden spatula stirring onions in warm oil",
    ],
    "confidence": 0.87,
    "uncertainty": "Exact oil quantity is not visible",
}

OLLAMA_OBS_2 = {
    "action": "simmering red tomato puree with onions",
    "visible_ingredients": ["tomato", "onion"],
    "visual_state": "thickening bright red-orange curry base inside steel kadhai with light steam",
    "texture_changes": ["thickening paste", "small surface bubbles"],
    "visual_evidence": [
        "reddish-orange gravy bubbling around edges",
        "steam rising over steel kadhai",
    ],
    "confidence": 0.82,
    "uncertainty": None,
}


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((72, 96, 3), dtype=np.uint8)
    image[:] = color
    assert cv2.imwrite(str(path), image)
    return path


def _ollama_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = {
        "local_demo_mode": True,
        "database_url": f"sqlite:///{tmp_path / 'ollama.sqlite'}",
        "upload_dir": tmp_path / "uploads",
        "audio_dir": tmp_path / "audio",
        "frames_dir": tmp_path / "frames",
        "aws_region": None,
        "aws_s3_bucket": None,
        "aws_bedrock_model_id": "",
        "aws_recipe_model_id": "",
        "ollama_min_frame_gap_seconds": 0.0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture(autouse=True)
def _reset_whisper_cache():
    whisper_service.clear_whisper_model_cache()
    yield
    whisper_service.clear_whisper_model_cache()


def test_ollama_provider_config_and_aws_validation_bypass(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCAL_DEMO_MODE", "true")
    monkeypatch.setenv("OLLAMA_VISION_MODEL", "qwen3-vl:2b")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/")
    monkeypatch.setenv("OLLAMA_MAX_FRAMES", "6")
    settings = Settings.from_environment()

    assert settings.resolved_transcription_provider() == "faster_whisper"
    assert settings.resolved_visual_analysis_provider() == "ollama"
    assert settings.resolved_recipe_generation_provider() == "demo"
    assert settings.ollama_vision_model == "qwen3-vl:2b"
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.ollama_max_frames == 6
    assert validate_visual_analysis_settings(settings) == "ollama"

    bad_ollama = _ollama_settings(tmp_path, ollama_vision_model="")
    with pytest.raises(VisualAnalysisConfigurationError, match="OLLAMA_VISION_MODEL"):
        validate_visual_analysis_settings(bad_ollama)

    aws_settings = Settings(local_demo_mode=False, aws_region=None)
    with pytest.raises(BedrockConfigurationError, match="AWS_REGION"):
        validate_visual_analysis_settings(aws_settings)


def test_ollama_session_reuses_client_and_sends_real_jpeg_bytes(tmp_path: Path, monkeypatch) -> None:
    settings = _ollama_settings(tmp_path, ollama_max_frames=2, ollama_keep_alive="15m")
    frame0 = _write_jpeg(settings.frames_dir / "job-o" / "0000.jpg", (20, 80, 200))
    frame1_dup = _write_jpeg(settings.frames_dir / "job-o" / "0001.jpg", (20, 80, 200))
    frame2 = _write_jpeg(settings.frames_dir / "job-o" / "0002.jpg", (210, 220, 240))

    client_creations = []
    chat_requests = []
    tag_requests = []
    passed_paths = []
    responses = [OLLAMA_OBS_1, OLLAMA_OBS_2]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            tag_requests.append(request)
            return httpx.Response(200, json={"models": [{"name": "qwen3-vl:2b"}]})
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            chat_requests.append(body)
            payload = responses[len(chat_requests) - 1]
            return httpx.Response(200, json={"message": {"content": json.dumps(payload)}})
        raise AssertionError(f"Unexpected path {request.url.path}")

    def fake_client_factory(cfg):
        client = httpx.Client(
            base_url=cfg.ollama_base_url,
            transport=httpx.MockTransport(handler),
        )
        client_creations.append(client)
        return client

    orig_analyze = ollama_vision_service.OllamaVisionSession.analyze_frame

    def spy_analyze(self, frame_path: Path, *, timestamp_seconds: float):
        passed_paths.append(frame_path)
        return orig_analyze(self, frame_path, timestamp_seconds=timestamp_seconds)

    monkeypatch.setattr(ollama_vision_service, "_create_http_client", fake_client_factory)
    monkeypatch.setattr(ollama_vision_service.OllamaVisionSession, "analyze_frame", spy_analyze)
    monkeypatch.setattr(
        visual_worker,
        "create_bedrock_runtime_client",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("AWS Bedrock must not be called")),
    )

    app = create_app(settings)

    async def seed() -> str:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="sabzi.mp4",
                    content_type="video/mp4",
                    size_bytes=12,
                    storage_path=str(tmp_path / "sabzi.mp4"),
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
                analysis = VisualAnalysis(job_id=job.id, status="queued", model_id=settings.ollama_vision_model)
                db.add(analysis)
                db.commit()
                return analysis.id

    analysis_id = asyncio.run(seed())
    visual_worker.run_visual_analysis(analysis_id, app.state.session_factory, settings)

    # One HTTP client and one /api/tags verification for the whole job; 2 deduplicated frames analyzed.
    assert len(client_creations) == 1
    assert len(tag_requests) == 1
    assert len(chat_requests) == 2
    assert passed_paths == [frame0.resolve(), frame2.resolve()]

    for req in chat_requests:
        assert req["model"] == "qwen3-vl:2b"
        assert req["keep_alive"] == "15m"
        assert req["stream"] is False
        encoded = req["messages"][1]["images"][0]
        raw = base64.b64decode(encoded)
        assert raw.startswith(b"\xff\xd8")

    with app.state.session_factory() as db:
        row = db.get(VisualAnalysis, analysis_id)
        assert row is not None
        assert row.status == "completed"
        assert row.model_id == "qwen3-vl:2b"
        assert [obs["timestamp_seconds"] for obs in row.observations] == [0.0, 5.0]
        assert row.observations[0]["frame_path"] == str(frame0.resolve())
        assert row.observations[1]["frame_path"] == str(frame2.resolve())
        assert row.observations[0]["observation"]["visible_ingredients"] == ["onion", "oil"]
        assert "kadhai" in row.observations[0]["observation"]["visual_state"]
        validated = VisualAnalysisRead.model_validate(row)
        assert len(validated.observations or []) == 2
    app.state.engine.dispose()


def test_ollama_errors_fail_safely_and_support_retry(tmp_path: Path, monkeypatch) -> None:
    settings = _ollama_settings(tmp_path)
    frame0 = _write_jpeg(settings.frames_dir / "job-err" / "0000.jpg", (30, 120, 210))
    app = create_app(settings)

    mode = {"state": "down"}

    def handler(request: httpx.Request) -> httpx.Response:
        if mode["state"] == "down":
            raise httpx.ConnectError("connection refused", request=request)
        if mode["state"] == "missing_model":
            return httpx.Response(200, json={"models": [{"name": "other:latest"}]})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3-vl:2b"}]})
        return httpx.Response(200, json={"message": {"content": json.dumps(OLLAMA_OBS_1)}})

    monkeypatch.setattr(
        ollama_vision_service,
        "_create_http_client",
        lambda cfg: httpx.Client(base_url=cfg.ollama_base_url, transport=httpx.MockTransport(handler)),
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="sabzi.mp4",
                    content_type="video/mp4",
                    size_bytes=10,
                    storage_path=str(tmp_path / "sabzi.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"frames": [{"timestamp_seconds": 1.5, "path": str(frame0)}]},
                )
                db.add(job)
                db.commit()
                guest_id, job_id = guest.public_id, job.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                first = await client.post(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id}, json={}
                )
                assert first.status_code == 202
                for _ in range(30):
                    state = (
                        await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})
                    ).json()
                    if state["status"] == "failed":
                        break
                    await asyncio.sleep(0.05)
                assert state["status"] == "failed"
                assert "unavailable" in state["error_details"].lower()

                mode["state"] = "missing_model"
                retry_missing = await client.post(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id}, json={"retry": True}
                )
                assert retry_missing.status_code == 202
                for _ in range(30):
                    state = (
                        await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})
                    ).json()
                    if state["status"] == "failed":
                        break
                    await asyncio.sleep(0.05)
                assert state["status"] == "failed"
                assert "ollama pull qwen3-vl:2b" in state["error_details"]

                mode["state"] = "ok"
                retry_ok = await client.post(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id}, json={"retry": True}
                )
                assert retry_ok.status_code == 202
                for _ in range(30):
                    state = (
                        await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})
                    ).json()
                    if state["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert state["status"] == "completed"
                assert state["observations"][0]["observation"]["action"] == OLLAMA_OBS_1["action"]

    asyncio.run(exercise())
    app.state.engine.dispose()


def test_ollama_rejects_unreadable_corrupt_frame(tmp_path: Path, monkeypatch) -> None:
    settings = _ollama_settings(tmp_path)
    corrupt = settings.frames_dir / "job-bad" / "bad.jpg"
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"not a jpeg")
    app = create_app(settings)

    async def seed() -> str:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="bad.mp4",
                    content_type="video/mp4",
                    size_bytes=5,
                    storage_path=str(tmp_path / "bad.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"frames": [{"timestamp_seconds": 0.0, "path": str(corrupt)}]},
                )
                db.add(job)
                db.flush()
                analysis = VisualAnalysis(job_id=job.id, status="queued", model_id=settings.ollama_vision_model)
                db.add(analysis)
                db.commit()
                return analysis.id

    analysis_id = asyncio.run(seed())
    visual_worker.run_visual_analysis(analysis_id, app.state.session_factory, settings)

    with app.state.session_factory() as db:
        row = db.get(VisualAnalysis, analysis_id)
        assert row is not None and row.status == "failed"
        assert "JPEG" in (row.error_details or "")
    app.state.engine.dispose()


def test_end_to_end_pipeline_whisper_plus_ollama_plus_demo_recipe(tmp_path: Path, monkeypatch) -> None:
    settings = _ollama_settings(tmp_path)
    app = create_app(settings)

    def fake_probe(video_path: Path, ffprobe_path: str = "ffprobe") -> VideoMetadata:
        return VideoMetadata(duration_seconds=6.0, width=640, height=360, frame_rate=30.0, has_audio=True)

    def fake_extract_audio(video_path: Path, audio_dir: Path, job_id: str, ffmpeg_path: str = "ffmpeg", has_audio: bool | None = None) -> Path:
        audio_dir.mkdir(parents=True, exist_ok=True)
        out = audio_dir / f"{job_id}.wav"
        out.write_bytes(b"RIFFreal")
        return out

    def fake_sample_frames(
        video_path: Path, frame_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120
    ) -> list[SampledFrame]:
        f0 = _write_jpeg(frame_dir / "0000.jpg", (20, 80, 200))
        f1 = _write_jpeg(frame_dir / "0001.jpg", (210, 220, 240))
        return [
            SampledFrame(timestamp_seconds=0.0, path=str(f0)),
            SampledFrame(timestamp_seconds=4.0, path=str(f1)),
        ]

    class FakeModel:
        def transcribe(self, audio_file: str, **kwargs):
            segs = iter(
                [
                    SimpleNamespace(
                        text="First stir the onion in oil.",
                        start=0.2,
                        end=2.0,
                        avg_logprob=math.log(0.91),
                    ),
                    SimpleNamespace(
                        text="Now add tomato puree and simmer.",
                        start=3.0,
                        end=5.0,
                        avg_logprob=math.log(0.88),
                    ),
                ]
            )
            return segs, SimpleNamespace(language="en", language_probability=0.95)

    obs_iter = iter([OLLAMA_OBS_1, OLLAMA_OBS_2])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3-vl:2b"}]})
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps(next(obs_iter))}})
        raise AssertionError(f"Unexpected {request.url.path}")

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FakeModel())
    monkeypatch.setattr(
        ollama_vision_service,
        "_create_http_client",
        lambda cfg: httpx.Client(base_url=cfg.ollama_base_url, transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(
        transcription_worker,
        "create_clients",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no AWS Transcribe")),
    )
    monkeypatch.setattr(
        visual_worker,
        "create_bedrock_runtime_client",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no AWS Bedrock")),
    )
    monkeypatch.setitem(sys.modules, "strands", None)

    async def flow() -> None:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                guest_id = (await client.post("/api/guests", json={})).json()["id"]
                upload = (
                    await client.post(
                        "/api/uploads",
                        data={"guest_id": guest_id},
                        files={"file": ("sabzi.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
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

                pipe_res = await client.post(
                    f"/api/jobs/{job_id}/pipeline",
                    json={"guest_id": guest_id, "dish_name": "Onion Tomato Sabzi", "cook_name": "Amma", "language": "English"},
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

                recipe_body = (
                    await client.get(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})
                ).json()
                assert "LOCAL DEMO MODE" in recipe_body["description"]
                assert "not generated by Strands/Bedrock AI" in recipe_body["description"]
                assert "real Faster-Whisper speech transcription and real visual frame observations" in recipe_body["description"]
                assert recipe_body["steps"][0]["spoken_phrase"] == "First stir the onion in oil."
                assert "steel kadhai" in recipe_body["steps"][0]["visual_cue"]
                assert any(ev["evidence_type"] == "spoken" for ev in recipe_body["steps"][0]["evidence"])
                assert any(ev["evidence_type"] == "visual" for ev in recipe_body["steps"][0]["evidence"])
                RecipeRead.model_validate(recipe_body)

    asyncio.run(flow())
    app.state.engine.dispose()
