"""Mock-only S3 derived storage and pipeline tests."""
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app.main import create_app
from app.models import Job, Upload, Transcript, PipelineRun, Recipe, VisualAnalysis
from app.services import derived_storage_factory as factory_module
from app.services.derived_artifact_storage import (
    ArtifactCorruptError, ArtifactNotFoundError, ArtifactStorageError, LocalDerivedArtifactStorage,
)
from app.services.derived_media import resolve_audio, resolve_job_frames
from app.services.derived_storage_factory import create_derived_storage, derived_storage_for_result
from app.services.frame_service import SampledFrame
from app.services.s3_derived_artifact_storage import S3DerivedArtifactStorage
from app.services.video_service import VideoMetadata
from app.workers import preprocessing, pipeline, transcription
from app.api.routes.jobs import _job_response


def aws_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "test failure"}}, operation)


class MemoryS3:
    """In-memory test double. No network client is created."""
    def __init__(self):
        self.objects = {}
        self.extra = {}
        self.fail = {}
        self.download_paths = []

    def check(self, operation):
        if operation in self.fail:
            raise self.fail[operation]

    def upload_file(self, path, bucket, key, ExtraArgs):
        self.check("upload_file")
        self.objects[bucket, key] = Path(path).read_bytes()
        self.extra[bucket, key] = ExtraArgs

    def put_object(self, *, Bucket, Key, Body, ContentType):
        self.check("put_object")
        self.objects[Bucket, Key] = Body
        self.extra[Bucket, Key] = {"ContentType": ContentType}

    def get_object(self, *, Bucket, Key):
        self.check("get_object")
        if (Bucket, Key) not in self.objects:
            raise aws_error("NoSuchKey", "GetObject")
        return {"Body": BytesIO(self.objects[Bucket, Key])}

    def head_object(self, *, Bucket, Key):
        self.check("head_object")
        if (Bucket, Key) not in self.objects:
            raise aws_error("404", "HeadObject")
        return {"ContentLength": len(self.objects[Bucket, Key])}

    def download_file(self, bucket, key, path):
        self.download_paths.append(Path(path))
        self.check("download_file")
        if (bucket, key) not in self.objects:
            raise aws_error("404", "DownloadFile")
        Path(path).write_bytes(self.objects[bucket, key])

    def delete_object(self, *, Bucket, Key):
        self.check("delete_object")
        self.objects.pop((Bucket, Key), None)


@pytest.fixture
def client():
    return MemoryS3()


def test_audio_round_trip_metadata_and_temporary_cleanup(tmp_path, client):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"audio content")
    store = S3DerivedArtifactStorage(client, "test-bucket")
    item = store.store_audio(path)
    reopened = S3DerivedArtifactStorage(client, "test-bucket")
    assert reopened.get_metadata(item.artifact_id) == item
    assert item.size_bytes == 13 and item.content_type == "audio/wav"
    assert reopened.exists(item.artifact_id)
    with reopened.resolve(item.artifact_id) as working:
        assert working.read_bytes() == path.read_bytes()
    assert not working.exists()
    reopened.delete(item.artifact_id)
    assert not reopened.exists(item.artifact_id)
    assert not client.objects


def test_frames_collection_order_and_owned_cleanup(tmp_path, client):
    paths = [tmp_path / "one.jpg", tmp_path / "two.png"]
    for index, path in enumerate(paths):
        path.write_bytes(bytes([index + 1]))
    store = S3DerivedArtifactStorage(client, "test-bucket")
    items = store.store_frames(zip(paths, [0.25, 3.5]))
    assert [x.frame_index for x in items] == [0, 1]
    assert [x.timestamp_seconds for x in items] == [0.25, 3.5]
    assert items[0].collection_id == items[1].collection_id
    for item, path in zip(items, paths):
        assert store.get_metadata(item.artifact_id) == item
        with store.resolve(item.artifact_id) as working:
            assert working.read_bytes() == path.read_bytes()
    audio = tmp_path / "other.wav"
    audio.write_bytes(b"other")
    other = store.store_audio(audio)
    store.delete_collection(items[0].collection_id)
    assert all(not store.exists(x.artifact_id) for x in items)
    assert store.exists(other.artifact_id)


def test_missing_corruption_and_failed_download_cleanup(tmp_path, client):
    path = tmp_path / "a.wav"; path.write_bytes(b"original")
    store = S3DerivedArtifactStorage(client, "test-bucket")
    item = store.store_audio(path)
    payload = ("test-bucket", f"derived-artifacts/{item.artifact_id}/content.wav")
    client.objects[payload] = b"modified"
    with pytest.raises(ArtifactCorruptError):
        with store.resolve(item.artifact_id):
            pass
    assert not client.download_paths[-1].parent.exists()
    del client.objects[payload]
    assert not store.exists(item.artifact_id)
    with pytest.raises(ArtifactNotFoundError):
        with store.resolve(item.artifact_id):
            pass
    assert not client.download_paths[-1].parent.exists()


@pytest.mark.parametrize("operation", ["upload_file", "put_object", "get_object", "head_object", "download_file", "delete_object"])
def test_provider_errors_are_reported_without_fallback(tmp_path, client, operation):
    path = tmp_path / "a.wav"; path.write_bytes(b"audio")
    store = S3DerivedArtifactStorage(client, "test-bucket")
    item = store.store_audio(path)
    client.fail[operation] = aws_error("AccessDenied", operation) if operation != "download_file" else OSError("network")
    with pytest.raises(ArtifactStorageError):
        if operation in {"upload_file", "put_object"}:
            store.store_audio(path)
        elif operation == "head_object":
            store.exists(item.artifact_id)
        elif operation == "delete_object":
            store.delete(item.artifact_id)
        else:
            with store.resolve(item.artifact_id):
                pass
    if operation == "download_file":
        assert not client.download_paths[-1].parent.exists()


def test_configuration_is_explicit_and_legacy_stays_local(tmp_path, client, monkeypatch):
    settings = Settings(upload_dir=tmp_path / "uploads", storage_provider="local",
                        derived_storage_provider="s3", aws_region="test-region", aws_s3_bucket="test-bucket")
    monkeypatch.setattr(factory_module, "_s3_client", lambda region: client)
    assert isinstance(create_derived_storage(settings), S3DerivedArtifactStorage)
    assert isinstance(derived_storage_for_result(settings, {}), LocalDerivedArtifactStorage)
    assert not isinstance(derived_storage_for_result(settings, {}), S3DerivedArtifactStorage)
    for invalid in (Settings(derived_storage_provider="unknown"),
                    Settings(derived_storage_provider="s3", aws_region="test-region"),
                    Settings(derived_storage_provider="s3", aws_s3_bucket="test-bucket")):
        with pytest.raises(ValueError, match="DERIVED_STORAGE_PROVIDER|AWS_REGION"):
            create_app(invalid)


@pytest.fixture
def s3_job(tmp_path, client, monkeypatch):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'test.sqlite'}", upload_dir=tmp_path / "uploads",
        audio_dir=tmp_path / "audio", frames_dir=tmp_path / "frames", storage_provider="local",
        derived_storage_provider="s3", aws_region="test-region", aws_s3_bucket="test-bucket",
        transcription_provider="faster_whisper", visual_analysis_provider="frames_only",
        recipe_generation_provider="grounded_local")
    monkeypatch.setattr(factory_module, "_s3_client", lambda region: client)
    engine, db_factory = create_database(settings.database_url)
    Base.metadata.create_all(engine)
    video = tmp_path / "uploads" / "video.mp4"
    video.parent.mkdir(); video.write_bytes(b"video fixture")
    with db_factory() as db:
        upload = Upload(filename="video.mp4", content_type="video/mp4", size_bytes=13,
                        storage_path=str(video), storage_provider="local")
        db.add(upload); db.flush()
        job = Job(upload_id=upload.id, status="queued")
        db.add(job); db.commit()
        job_id = job.id
    def audio(video, directory, *args):
        directory.mkdir(parents=True)
        path = directory / "audio.wav"; path.write_bytes(b"audio fixture")
        return path
    def frames(video, directory, *args):
        directory.mkdir(parents=True)
        paths = [directory / "a.jpg", directory / "b.jpg"]
        for path in paths:
            path.write_bytes(b"frame fixture")
        return [SampledFrame(0.0, str(paths[0])), SampledFrame(2.0, str(paths[1]))]
    monkeypatch.setattr(preprocessing, "probe_video", lambda *args: VideoMetadata(5, 10, 10, 25, True))
    monkeypatch.setattr(preprocessing, "extract_audio", audio)
    monkeypatch.setattr(preprocessing, "sample_frames", frames)
    try:
        preprocessing.run_preprocessing(job_id, db_factory, settings)
        with db_factory() as db:
            job = db.get(Job, job_id)
            assert job.status == "completed"
            result = dict(job.result)
            public = _job_response(job)["result"]
            assert "derived_storage" not in public and "audio_artifact" not in public
        yield settings, db_factory, job_id, result
    finally:
        engine.dispose()


def test_s3_pipeline_reuses_manual_transcript(s3_job, monkeypatch):
    settings, db_factory, job_id, result = s3_job
    assert result["derived_storage"]["provider"] == "s3"
    assert [f["timestamp_seconds"] for f in result["frames"]] == [0, 2]
    with resolve_audio(result, settings) as audio:
        assert audio.read_bytes() == b"audio fixture"
    with resolve_job_frames(result, settings) as frames:
        assert len(frames) == 2 and Path(frames[0]["path"]).read_bytes() == b"frame fixture"
    def forbidden(*args, **kwargs):
        raise AssertionError("ASR must not run for a completed manual transcript")
    monkeypatch.setattr(pipeline, "run_transcription", forbidden)
    with db_factory() as db:
        db.add(Transcript(job_id=job_id, status="completed", text="Add 2 cups of rice.",
                          segments=[{"text": "Add 2 cups of rice.", "source": "user_provided",
                                     "start_seconds": None, "end_seconds": None}], detected_languages=[]))
        run = PipelineRun(job_id=job_id, status="queued")
        db.add(run); db.commit()
        run_id = run.id
    pipeline.run_pipeline(run_id, db_factory, settings)
    with db_factory() as db:
        assert db.get(PipelineRun, run_id).status == "completed"
        assert db.query(VisualAnalysis).filter_by(job_id=job_id).one().observations == []
        recipe = db.query(Recipe).filter_by(job_id=job_id).one()
        assert recipe.steps[0].evidence[0].source_reference == "manual:speech:0"


def test_s3_failure_propagates_to_stage(s3_job, client):
    settings, db_factory, job_id, result = s3_job
    client.fail["download_file"] = OSError("network unavailable")
    with db_factory() as db:
        run = PipelineRun(job_id=job_id, status="queued")
        db.add(run); db.commit()
        run_id = run.id
    pipeline.run_pipeline(run_id, db_factory, settings)
    with db_factory() as db:
        assert db.get(PipelineRun, run_id).failed_stage == "transcription"
        assert db.query(Transcript).filter_by(job_id=job_id).one().status == "failed"
    assert not (settings.upload_dir.parent / "derived-artifacts").exists()


def test_collection_manifest_cannot_delete_another_collection(tmp_path, client):
    path = tmp_path / "frame.jpg"; path.write_bytes(b"frame")
    store = S3DerivedArtifactStorage(client, "test-bucket")
    first = store.store_frames([(path, 0)])[0]
    second = store.store_frames([(path, 1)])[0]
    key = ("test-bucket", f"derived-artifacts/collections/{first.collection_id}.json")
    client.objects[key] = json.dumps({"collection_id": first.collection_id,
                                      "artifact_ids": [second.artifact_id]}).encode()
    with pytest.raises(ArtifactCorruptError):
        store.delete_collection(first.collection_id)
    assert store.exists(first.artifact_id) and store.exists(second.artifact_id)
