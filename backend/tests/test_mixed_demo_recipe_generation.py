"""Regression tests for mixed-mode real transcription + demo visual/recipe generation."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.models import Evidence, Guest, Job, Recipe, Transcript, Upload, VisualAnalysis
from app.schemas.recipe import RecipeRead
from app.schemas.recipe_generation import RecipeDraft
from app.services.demo_service import DEMO_VISUAL_MODEL_ID, build_demo_visual_observation
from app.services.frame_service import SampledFrame
from app.services.recipe_generation_service import (
    RecipeEvidenceError,
    source_registry,
    validate_and_materialize,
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


def _mixed_settings(tmp_path: Path) -> Settings:
    return Settings(
        local_demo_mode=True,
        visual_analysis_provider="demo",
        database_url=f"sqlite:///{tmp_path / 'mixed_demo.sqlite'}",
        upload_dir=tmp_path / "uploads",
        audio_dir=tmp_path / "audio",
        frames_dir=tmp_path / "frames",
        aws_region=None,
        aws_s3_bucket=None,
        aws_bedrock_model_id="",
        aws_recipe_model_id="",
        aws_bedrock_min_frame_gap_seconds=0.0,
    )


def test_mixed_mode_home_pasta_with_telugu_and_english_whisper_excludes_halwa_demo(
    tmp_path: Path, monkeypatch
) -> None:
    whisper_service.clear_whisper_model_cache()
    settings = _mixed_settings(tmp_path)
    app = create_app(settings)

    def fake_probe(video_path: Path, ffprobe_path: str = "ffprobe") -> VideoMetadata:
        return VideoMetadata(duration_seconds=45.0, width=640, height=360, frame_rate=30.0, has_audio=True)

    def fake_extract_audio(video_path: Path, audio_dir: Path, job_id: str, ffmpeg_path: str = "ffmpeg", has_audio: bool | None = None) -> Path:
        audio_dir.mkdir(parents=True, exist_ok=True)
        out = audio_dir / f"{job_id}.wav"
        out.write_bytes(b"RIFFreal")
        return out

    def fake_sample_frames(
        video_path: Path, frame_dir: Path, interval_seconds: float = 5.0, max_frames: int = 120
    ) -> list[SampledFrame]:
        f0 = _write_jpeg(frame_dir / "0000.jpg", (20, 90, 200))
        f1 = _write_jpeg(frame_dir / "0001.jpg", (180, 210, 230))
        return [
            SampledFrame(timestamp_seconds=0.0, path=str(f0)),
            SampledFrame(timestamp_seconds=10.0, path=str(f1)),
        ]

    spoken_segments = [
        ("ముందుగా నీళ్లు మరిగించి పాస్తా ఉడికించాలి.", 0.0, 5.2, 0.89, "te"),
        ("Add pasta into boiling water.", 5.5, 9.0, 0.92, "en"),
        ("తరువాత పాన్‌లో వెల్లుల్లి వేయించండి.", 9.5, 14.0, 0.86, "te"),
        ("1 green chilli", 14.5, 17.0, 0.81, "en"),
        ("1 onion", 17.2, 19.8, 0.84, "en"),
        ("Toss the cooked pasta with sauce.", 20.0, 25.0, 0.9, "en"),
        ("Serve hot with pepper.", 25.5, 29.0, 0.88, "en"),
    ]

    class FakeWhisperModel:
        def transcribe(self, audio_file: str, **kwargs):
            segs = iter(
                [
                    SimpleNamespace(
                        text=text,
                        start=start,
                        end=end,
                        avg_logprob=math.log(conf),
                        language=lang,
                    )
                    for text, start, end, conf, lang in spoken_segments
                ]
            )
            return segs, SimpleNamespace(language="te", language_probability=0.95)

    monkeypatch.setattr(preprocessing_worker, "probe_video", fake_probe)
    monkeypatch.setattr(preprocessing_worker, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(preprocessing_worker, "sample_frames", fake_sample_frames)
    monkeypatch.setattr(whisper_service, "_create_whisper_model", lambda size, **kw: FakeWhisperModel())
    monkeypatch.setattr(
        transcription_worker,
        "create_clients",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("AWS Transcribe/S3 must not be called")),
    )
    monkeypatch.setattr(
        visual_worker,
        "create_bedrock_runtime_client",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("AWS Bedrock must not be called")),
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
                        files={"file": ("home_pasta.mp4", b"0000ftyp" + b"0" * 16, "video/mp4")},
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
                    json={"guest_id": guest_id, "dish_name": "HOME PASTA", "cook_name": "Amma", "language": "English"},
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

                recipe = (await client.get(f"/api/recipes/{recipe_id}", params={"guest_id": guest_id})).json()
                RecipeRead.model_validate(recipe)

                assert recipe["title"] == "HOME PASTA"
                assert "simulated demo" in (recipe["description"] or "").lower()
                assert "real Faster-Whisper transcription" in (recipe["description"] or "")

                # Hardcoded Gajar ka halwa demo ingredients and actions must not appear.
                serialized = repr(recipe).casefold()
                for forbidden in ("carrot", "ghee", "cardamom", "preparing carrot", "warming ghee", "adding milk"):
                    assert forbidden not in serialized
                assert recipe["ingredients"] == []

                # All 7 real Telugu & English transcript segments are preserved accurately without fake visual evidence.
                assert len(recipe["steps"]) == len(spoken_segments)
                for index, (step, (expected_text, expected_start, _, _, _)) in enumerate(
                    zip(recipe["steps"], spoken_segments)
                ):
                    assert expected_text in step["instruction"]
                    assert step["spoken_phrase"] == expected_text
                    assert step["timestamp_seconds"] == pytest.approx(expected_start)
                    assert step["visual_cue"] is None
                    assert len(step["evidence"]) == 1
                    assert step["evidence"][0]["evidence_type"] == "spoken"
                    assert step["evidence"][0]["source_reference"] == f"speech:{index}"
                    assert step["evidence"][0]["content"] == expected_text

            with app.state.session_factory() as db:
                assert db.query(VisualAnalysis).filter_by(job_id=job_id).one().model_id == DEMO_VISUAL_MODEL_ID
                assert db.query(Evidence).filter(Evidence.evidence_type == "visual").count() == 0
                assert db.query(Recipe).filter_by(id=recipe_id).one().title == "HOME PASTA"

    try:
        asyncio.run(flow())
    finally:
        whisper_service.clear_whisper_model_cache()
        app.state.engine.dispose()


def test_evidence_validation_blocks_simulated_visual_evidence_when_real_speech_exists() -> None:
    real_segments = [
        {"text": "Boil pasta in salted water.", "start_seconds": 1.0, "confidence": 0.9},
    ]
    demo_observations = [
        {
            "timestamp_seconds": 0.0,
            "frame_path": "frame_0.jpg",
            "observation": build_demo_visual_observation(0.0, frame_index=0).model_dump(),
        }
    ]
    sources = source_registry(real_segments, demo_observations, speech_is_demo=False, visual_is_demo=True)
    assert sources["speech:0"]["simulated"] is False
    assert sources["visual:0"]["simulated"] is True

    # Draft citing simulated demo ingredient ("carrot") must be rejected.
    bad_ingredient_draft = RecipeDraft.model_validate(
        {
            "title": "HOME PASTA",
            "description": "Mixed test",
            "ingredients": [{"name": "carrot", "quantity_text": None, "evidence_refs": ["visual:0"]}],
            "steps": [{"instruction": "Boil pasta in salted water.", "evidence_refs": ["speech:0"]}],
        }
    )
    with pytest.raises(RecipeEvidenceError, match="Simulated demo sources"):
        validate_and_materialize(bad_ingredient_draft, sources)

    # Draft citing simulated demo visual observation on a step must also be rejected.
    bad_step_draft = RecipeDraft.model_validate(
        {
            "title": "HOME PASTA",
            "description": "Mixed test",
            "ingredients": [],
            "steps": [
                {
                    "instruction": "Warm ghee and prepare carrot",
                    "evidence_refs": ["speech:0", "visual:0"],
                }
            ],
        }
    )
    with pytest.raises(RecipeEvidenceError, match="Simulated demo sources"):
        validate_and_materialize(bad_step_draft, sources)

    # Grounded speech-only draft passes and replaces unsupported quantities with "Ask the cook".
    valid_draft = RecipeDraft.model_validate(
        {
            "title": "HOME PASTA",
            "description": "Mixed test",
            "ingredients": [{"name": "pasta", "quantity_text": "2 cups", "evidence_refs": ["speech:0"]}],
            "steps": [{"instruction": "Boil pasta in salted water.", "evidence_refs": ["speech:0"]}],
        }
    )
    materialized = validate_and_materialize(valid_draft, sources)
    assert materialized["ingredients"] == [
        {"name": "pasta", "quantity_text": "Ask the cook", "quantity_known": False}
    ]
    assert materialized["steps"][0]["visual_cue"] is None
    assert materialized["steps"][0]["spoken_phrase"] == "Boil pasta in salted water."
