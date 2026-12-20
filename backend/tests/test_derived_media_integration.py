"""Local preprocessing and artifact-reference integration."""
from pathlib import Path

import pytest

from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app.models import Job, Upload, Transcript, VisualAnalysis, PipelineRun
from app.services.derived_artifact_storage import LocalDerivedArtifactStorage
from app.services.derived_media import resolve_audio, resolve_job_frames
from app.services.frame_service import SampledFrame
from app.services.video_service import VideoMetadata
from app.workers import preprocessing, transcription, visual_analysis, pipeline
from app.services.frame_only_service import FRAMES_ONLY_MODEL_ID
from app.api.routes.jobs import _job_response


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}",
        upload_dir=tmp_path / "uploads", audio_dir=tmp_path / "audio", frames_dir=tmp_path / "frames",
        storage_provider="local", transcription_provider="faster_whisper",
        visual_analysis_provider="frames_only", recipe_generation_provider="grounded_local")
    engine, factory = create_database(settings.database_url)
    Base.metadata.create_all(engine)
    video = tmp_path / "uploads" / "video.mp4"
    video.parent.mkdir()
    video.write_bytes(b"video fixture")
    with factory() as db:
        upload = Upload(filename="video.mp4", content_type="video/mp4", size_bytes=13,
                        storage_path=str(video), storage_provider="local")
        db.add(upload); db.flush()
        job = Job(upload_id=upload.id, status="queued")
        db.add(job); db.commit()
        job_id = job.id

    def audio(video, directory, job_id, *args):
        directory.mkdir(parents=True)
        path = directory / "sample.wav"
        path.write_bytes(b"audio fixture")
        return path

    def frames(video, directory, *args):
        directory.mkdir(parents=True)
        paths = [directory / "a.jpg", directory / "b.jpg"]
        for i, path in enumerate(paths):
            path.write_bytes(f"frame {i}".encode())
        return [SampledFrame(0.0, str(paths[0])), SampledFrame(2.5, str(paths[1]))]

    monkeypatch.setattr(preprocessing, "probe_video", lambda *args: VideoMetadata(5, 10, 10, 25, True))
    monkeypatch.setattr(preprocessing, "extract_audio", audio)
    monkeypatch.setattr(preprocessing, "sample_frames", frames)
    try:
        preprocessing.run_preprocessing(job_id, factory, settings)
        with factory() as db:
            job = db.get(Job, job_id)
            assert job.status == "completed"
            result = dict(job.result)
        yield settings, factory, job_id, result
    finally:
        engine.dispose()


def test_preprocessing_persists_reopenable_metadata(prepared):
    settings, factory, job_id, result = prepared
    assert result["audio_extracted"] and "audio_path" not in result
    assert result["audio_artifact"]["content_type"] == "audio/wav"
    assert [f["frame_index"] for f in result["frames"]] == [0, 1]
    assert [f["timestamp_seconds"] for f in result["frames"]] == [0, 2.5]
    with resolve_audio(result, settings) as path:
        assert path.read_bytes() == b"audio fixture"
    with resolve_job_frames(result, settings) as frames:
        assert [Path(f["path"]).read_bytes() for f in frames] == [b"frame 0", b"frame 1"]
    with factory() as db:
        response = _job_response(db.get(Job, job_id))["result"]
        assert "audio_artifact" not in response
        assert response["frames"] == [{"timestamp_seconds": 0.0}, {"timestamp_seconds": 2.5}]


def test_downstream_workers_resolve_artifacts(prepared, monkeypatch):
    settings, factory, job_id, result = prepared
    seen = []
    def transcribe(path, config, **kwargs):
        seen.append(path.read_bytes())
        return {"text": "Add rice.", "segments": [{"text": "Add rice.", "start_seconds": 0}],
                "detected_languages": []}
    monkeypatch.setattr(transcription, "transcribe_audio_with_whisper", transcribe)
    with factory() as db:
        speech = Transcript(job_id=job_id, status="queued")
        vision = VisualAnalysis(job_id=job_id, status="queued", model_id=FRAMES_ONLY_MODEL_ID)
        db.add_all([speech, vision]); db.commit()
        speech_id, vision_id = speech.id, vision.id
    transcription.run_transcription(speech_id, factory, settings)
    visual_analysis.run_visual_analysis(vision_id, factory, settings)
    with factory() as db:
        assert db.get(Transcript, speech_id).status == "completed"
        analysis = db.get(VisualAnalysis, vision_id)
        assert analysis.status == "completed" and analysis.observations == []
        assert db.get(Job, job_id).result["frame_only_indices"] == [0, 1]
    assert seen == [b"audio fixture"]


def test_missing_audio_fails_transcription_and_pipeline(prepared, monkeypatch):
    settings, factory, job_id, result = prepared
    LocalDerivedArtifactStorage.from_settings(settings).delete(result["audio_artifact"]["artifact_id"])
    def forbidden(*args, **kwargs):
        raise AssertionError("Transcription must not receive missing audio")
    monkeypatch.setattr(transcription, "transcribe_audio_with_whisper", forbidden)
    with factory() as db:
        run = PipelineRun(job_id=job_id, status="queued")
        db.add(run); db.commit()
        run_id = run.id
    pipeline.run_pipeline(run_id, factory, settings)
    with factory() as db:
        assert db.get(PipelineRun, run_id).failed_stage == "transcription"
        speech = db.query(Transcript).filter_by(job_id=job_id).one()
        assert speech.status == "failed" and "not found" in speech.error_details


def test_missing_frame_fails_visual_stage(prepared):
    settings, factory, job_id, result = prepared
    LocalDerivedArtifactStorage.from_settings(settings).delete(result["frames"][0]["artifact_id"])
    with factory() as db:
        vision = VisualAnalysis(job_id=job_id, status="queued", model_id=FRAMES_ONLY_MODEL_ID)
        db.add(vision); db.commit()
        vision_id = vision.id
    visual_analysis.run_visual_analysis(vision_id, factory, settings)
    with factory() as db:
        assert db.get(VisualAnalysis, vision_id).status == "failed"
        assert not db.get(VisualAnalysis, vision_id).observations


def test_legacy_paths_still_resolve(tmp_path):
    settings = Settings(audio_dir=tmp_path / "audio", frames_dir=tmp_path / "frames")
    settings.audio_dir.mkdir(); settings.frames_dir.mkdir()
    audio, frame = settings.audio_dir / "old.wav", settings.frames_dir / "old.jpg"
    audio.write_bytes(b"old audio"); frame.write_bytes(b"old frame")
    result = {"audio_path": str(audio), "frames": [{"path": str(frame), "timestamp_seconds": 1.0}],
              "frame_only_indices": [0]}
    with resolve_audio(result, settings) as path:
        assert path == audio.resolve()
    with resolve_job_frames(result, settings, recorded=True) as frames:
        assert frames[0]["path"] == str(frame.resolve())


def test_failed_preprocessing_removes_only_unpublished_artifacts(prepared, monkeypatch):
    settings, factory, job_id, result = prepared
    storage = LocalDerivedArtifactStorage.from_settings(settings)
    existing = {p.name for p in storage.root.iterdir()}
    with factory() as db:
        original = db.get(Job, job_id)
        retry = Job(upload_id=original.upload_id, status="queued")
        db.add(retry); db.commit()
        retry_id = retry.id
    def fail_frames(*args):
        raise RuntimeError("frame extraction failed")
    monkeypatch.setattr(preprocessing, "sample_frames", fail_frames)
    preprocessing.run_preprocessing(retry_id, factory, settings)
    with factory() as db:
        assert db.get(Job, retry_id).status == "failed"
    assert {p.name for p in storage.root.iterdir()} == existing
    assert storage.exists(result["audio_artifact"]["artifact_id"])
