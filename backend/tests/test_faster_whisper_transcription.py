"""Tests for local Faster-Whisper transcription with independent demo visual/recipe stages."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
import sys
import cv2
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.models import Guest, Job, Recipe, Transcript, Upload, VisualAnalysis
from app.schemas.recipe import RecipeRead
from app.schemas.transcript import TranscriptRead
from app.services.demo_service import DEMO_RECIPE_MODEL_ID, DEMO_VISUAL_MODEL_ID
from app.services.frame_service import SampledFrame
from app.services.transcribe_service import (
    TranscriptionConfigurationError,
    validate_transcription_settings,
)
from app.services.video_service import VideoMetadata
from app.services import whisper_service
from app.workers import preprocessing as preprocessing_worker
from app.workers import transcription as transcription_worker
from app.workers import visual_analysis as visual_worker


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = np.zeros((72, 96, 3), dtype=np.uint8)
    image[:] = color
    assert cv2.imwrite(str(path), image)
    return path


def _whisper_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = {
        "local_demo_mode": True,
        "visual_analysis_provider": "demo",
        "database_url": f"sqlite:///{tmp_path / 'whisper.sqlite'}",
        "upload_dir": tmp_path / "uploads",
        "audio_dir": tmp_path / "audio",
        "frames_dir": tmp_path / "frames",
        "aws_region": None,
        "aws_s3_bucket": None,
        "aws_bedrock_model_id": "",
        "aws_recipe_model_id": "",
        "aws_bedrock_min_frame_gap_seconds": 0.0,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture(autouse=True)
def _reset_whisper_cache():
    whisper_service.clear_whisper_model_cache()
    yield
    whisper_service.clear_whisper_model_cache()


def test_stage_separation_and_whisper_env_settings(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCAL_DEMO_MODE", "true")
    monkeypatch.setenv("WHISPER_MODEL_SIZE", "small")
    monkeypatch.setenv("WHISPER_DEVICE", "cpu")
    monkeypatch.setenv("WHISPER_COMPUTE_TYPE", "int8")
    settings = Settings.from_environment()

    assert settings.local_demo_mode is True
    assert settings.resolved_transcription_provider() == "faster_whisper"
    assert settings.resolved_visual_analysis_provider() == "ollama"
    assert settings.resolved_recipe_generation_provider() == "demo"
    assert settings.whisper_model_size == "small"

    # Independent stage overrides also work when LOCAL_DEMO_MODE=false.
    mixed = Settings(
        local_demo_mode=False,
        transcription_provider="faster_whisper",
        visual_analysis_provider="demo",
        recipe_generation_provider="demo",
    )
    assert mixed.resolved_transcription_provider() == "faster_whisper"
    assert mixed.resolved_visual_analysis_provider() == "demo"
    assert mixed.resolved_recipe_generation_provider() == "demo"
    validated = validate_transcription_settings(mixed)
    assert validated["provider"] == "faster-whisper"
    assert validated["model"] == "small"


def test_whisper_runtime_defaults_to_cpu_int8_and_supports_cuda(monkeypatch) -> None:
    monkeypatch.setattr(whisper_service, "_cuda_available", lambda: False)
    assert whisper_service.resolve_whisper_runtime("auto", "auto") == ("cpu", "int8")

    monkeypatch.setattr(whisper_service, "_cuda_available", lambda: True)
    assert whisper_service.resolve_whisper_runtime("auto", "auto") == ("cuda", "float16")
    assert whisper_service.resolve_whisper_runtime("cpu", "auto") == ("cpu", "int8")

    with pytest.raises(TranscriptionConfigurationError):
        validate_transcription_settings(
            Settings(local_demo_mode=True, whisper_device="tpu")
        )
    with pytest.raises(TranscriptionConfigurationError):
        validate_transcription_settings(
            Settings(local_demo_mode=True),
            override_code="zz-ZZ",
        )


def test_whisper_model_loads_once_and_passes_real_audio_path(tmp_path: Path, monkeypatch) -> None:
    settings = _whisper_settings(tmp_path, whisper_device="cpu", whisper_compute_type="int8")
    audio_a = tmp_path / "audio" / "a.wav"
    audio_b = tmp_path / "audio" / "b.wav"
    audio_a.parent.mkdir(parents=True, exist_ok=True)
    audio_a.write_bytes(b"RIFFaudioA")
    audio_b.write_bytes(b"RIFFaudioB")

    init_calls = []
    transcribe_calls = []

    class FakeModel:
        def __init__(self, model_size: str, **kwargs):
            init_calls.append((model_size, kwargs))

        def transcribe(self, audio_file: str, **kwargs):
            transcribe_calls.append((audio_file, kwargs))
            segments = iter(
                [
                    SimpleNamespace(
                        text="  Gajar ko kadukas karenge  ",
                        start=0.25,
                        end=2.4,
                        avg_logprob=math.log(0.92),
                    ),
                    SimpleNamespace(
                        text="thoda sa ghee dalenge",
                        start=2.6,
                        end=4.5,
                        avg_logprob=None,
                    ),
                ]
            )
            info = SimpleNamespace(language="hi", language_probability=0.96)
            return segments, info

    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FakeModel(size, **kw))

    first = whisper_service.transcribe_audio_with_whisper(audio_a, settings)
    second = whisper_service.transcribe_audio_with_whisper(audio_b, settings, requested_language_code="hi-IN")

    # Model initialized once and reused across calls and segments.
    assert len(init_calls) == 1
    assert init_calls[0][0] == "small"
    assert init_calls[0][1]["device"] == "cpu"
    assert init_calls[0][1]["compute_type"] == "int8"

    # Real local audio paths passed; multilingual auto-detect on first, explicit 'hi' on second.
    assert transcribe_calls[0][0] == str(audio_a)
    assert transcribe_calls[0][1]["language"] is None
    assert transcribe_calls[0][1]["multilingual"] is True
    assert transcribe_calls[1][0] == str(audio_b)
    assert transcribe_calls[1][1]["language"] == "hi"
    assert transcribe_calls[1][1]["multilingual"] is False

    assert first["text"] == "Gajar ko kadukas karenge thoda sa ghee dalenge"
    assert "DEMO" not in first["text"].upper()
    assert first["segments"][0] == {
        "text": "Gajar ko kadukas karenge",
        "start_seconds": 0.25,
        "end_seconds": 2.4,
        "confidence": 0.92,
        "language_code": "hi",
    }
    # Confidence is None when unavailable rather than fabricated.
    assert first["segments"][1]["confidence"] is None
    assert first["detected_languages"][0]["language_code"] == "hi"
    assert first["detected_languages"][0]["confidence"] == 0.96
    assert first["detected_languages"][0]["provider"] == "faster-whisper"
    assert first["detected_languages"][0]["is_demo"] is False
    assert first["detected_languages"][0]["transcription_type"] == "real"


def test_transcription_worker_uses_faster_whisper_without_aws_and_persists_db(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _whisper_settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "real-audio.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFreal")

    monkeypatch.setattr(
        transcription_worker,
        "create_clients",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("AWS Transcribe/S3 must not be called")),
    )

    seen_paths = []

    class FakeModel:
        def transcribe(self, audio_file: str, **kwargs):
            seen_paths.append(audio_file)
            segs = iter(
                [
                    SimpleNamespace(
                        text="Boil one cup water.",
                        start=0.0,
                        end=1.8,
                        words=[SimpleNamespace(probability=0.88), SimpleNamespace(probability=0.94)],
                    ),
                    SimpleNamespace(
                        text="Add crushed ginger.",
                        start=2.0,
                        end=3.6,
                        avg_logprob=math.log(0.85),
                    ),
                ]
            )
            return segs, SimpleNamespace(language="en", language_probability=0.99)

    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FakeModel())

    async def seed() -> tuple[str, str]:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Cook")
                db.add(guest)
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="chai.mp4",
                    content_type="video/mp4",
                    size_bytes=20,
                    storage_path=str(tmp_path / "chai.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={"audio_path": str(audio_path), "frames": []},
                )
                db.add(job)
                db.flush()
                transcript = Transcript(job_id=job.id, status="queued")
                db.add(transcript)
                db.commit()
                return job.id, transcript.id

    job_id, transcript_id = asyncio.run(seed())
    transcription_worker.run_transcription(transcript_id, app.state.session_factory, settings)

    assert seen_paths == [str(audio_path)]
    with app.state.session_factory() as db:
        row = db.get(Transcript, transcript_id)
        assert row is not None
        assert row.status == "completed"
        assert row.aws_job_id is None
        assert row.text == "Boil one cup water. Add crushed ginger."
        assert row.segments[0]["confidence"] == 0.91
        assert row.segments[1]["confidence"] == 0.85
        assert row.detected_languages[0]["provider"] == "faster-whisper"
        assert row.detected_languages[0]["is_demo"] is False
        validated = TranscriptRead.model_validate(row)
        assert validated.segments[0]["text"] == "Boil one cup water."
    app.state.engine.dispose()


def test_pipeline_runs_real_whisper_transcription_with_demo_visual_and_demo_recipe(
    tmp_path: Path, monkeypatch
) -> None:
    settings = _whisper_settings(tmp_path)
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
        f0 = _write_jpeg(frame_dir / "0000.jpg", (15, 90, 200))
        f1 = _write_jpeg(frame_dir / "0001.jpg", (190, 210, 230))
        return [
            SampledFrame(timestamp_seconds=0.0, path=str(f0)),
            SampledFrame(timestamp_seconds=4.0, path=str(f1)),
        ]

    class FakeModel:
        def transcribe(self, audio_file: str, **kwargs):
            segs = iter(
                [
                    SimpleNamespace(
                        text="First heat thoda sa ghee in the pan.",
                        start=0.2,
                        end=2.1,
                        avg_logprob=math.log(0.91),
                    ),
                    SimpleNamespace(
                        text="Ab doodh daalenge.",
                        start=3.2,
                        end=4.8,
                        avg_logprob=math.log(0.87),
                    ),
                ]
            )
            return segs, SimpleNamespace(language="hi", language_probability=0.93)

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FakeModel())
    monkeypatch.setattr(
        transcription_worker,
        "create_clients",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no AWS")),
    )
    monkeypatch.setattr(
        visual_worker,
        "create_bedrock_runtime_client",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no Bedrock")),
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
                        files={"file": ("halwa.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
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
                    json={"guest_id": guest_id, "dish_name": "Real Audio Halwa", "cook_name": "Nani", "language": "English"},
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

                transcript_body = (
                    await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id})
                ).json()
                assert transcript_body["text"] == "First heat thoda sa ghee in the pan. Ab doodh daalenge."
                assert transcript_body["detected_languages"][0]["provider"] == "faster-whisper"
                assert transcript_body["detected_languages"][0]["is_demo"] is False

                visual_body = (
                    await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": guest_id})
                ).json()
                assert visual_body["model_id"] == DEMO_VISUAL_MODEL_ID

                recipe_body = (
                    await client.get(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})
                ).json()
                assert "real Faster-Whisper transcription" in recipe_body["description"]
                assert recipe_body["steps"][0]["spoken_phrase"] == "First heat thoda sa ghee in the pan."
                assert recipe_body["steps"][1]["spoken_phrase"] == "Ab doodh daalenge."
                RecipeRead.model_validate(recipe_body)

            with app.state.session_factory() as db:
                assert db.query(Transcript).filter_by(job_id=job_id).one().aws_job_id is None
                assert db.query(VisualAnalysis).filter_by(job_id=job_id).one().model_id == DEMO_VISUAL_MODEL_ID
                assert db.query(Recipe).filter_by(id=recipe_id).one().title == "Real Audio Halwa"

    asyncio.run(flow())
    app.state.engine.dispose()


def test_faster_whisper_failure_and_retry_preserve_guest_scope(tmp_path: Path, monkeypatch) -> None:
    settings = _whisper_settings(tmp_path)
    app = create_app(settings)
    audio_path = settings.audio_dir / "retry.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFretry")

    attempts = {"count": 0}

    class FlakyModel:
        def transcribe(self, audio_file: str, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("temporary whisper decode error")
            return iter([SimpleNamespace(text="Namaste.", start=0.0, end=1.0, avg_logprob=None)]), SimpleNamespace(
                language="hi", language_probability=0.9
            )

    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FlakyModel())

    async def run() -> None:
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest = Guest(display_name="Guest")
                other = Guest(display_name="Other")
                db.add_all([guest, other])
                db.flush()
                upload = Upload(
                    guest_id=guest.id,
                    filename="v.mp4",
                    content_type="video/mp4",
                    size_bytes=5,
                    storage_path=str(tmp_path / "v.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(upload_id=upload.id, status="completed", result={"audio_path": str(audio_path)})
                db.add(job)
                db.commit()
                guest_id, other_id, job_id = guest.public_id, other.public_id, job.id

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                first = await client.post(
                    f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id}, json={}
                )
                assert first.status_code == 202
                for _ in range(30):
                    state = (await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id})).json()
                    if state["status"] == "failed":
                        break
                    await asyncio.sleep(0.05)
                assert state["status"] == "failed"
                assert "temporary whisper decode error" in state["error_details"]

                foreign = await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": other_id})
                assert foreign.status_code == 404

                retried = await client.post(
                    f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id}, json={"retry": True}
                )
                assert retried.status_code == 202
                for _ in range(30):
                    done = (await client.get(f"/api/jobs/{job_id}/transcription", params={"guest_id": guest_id})).json()
                    if done["status"] == "completed":
                        break
                    await asyncio.sleep(0.05)
                assert done["status"] == "completed"
                assert done["text"] == "Namaste."

    asyncio.run(run())
    app.state.engine.dispose()
