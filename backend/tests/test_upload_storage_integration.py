"""Upload and preprocessing integration tests with an in-memory S3 substitute."""
from pathlib import Path
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException
from starlette.requests import Request
from sqlalchemy import func, select

from app.api.routes import uploads
from app.core.config import Settings
from app.database.session import get_session
from app.database.base import Base
from app.main import create_app
from app.models.guest import Guest
from app.models.job import Job
from app.models.upload import Upload
from app.services import video_storage
from app.services.video_service import VideoMetadata
from app.workers import preprocessing

VIDEO = b"0000ftyp" + b"video-data"


@pytest.fixture
def setup_storage(tmp_path, monkeypatch):
    objects = {}
    working_paths = []
    s3 = Mock()

    def upload(source, bucket, key, **kwargs):
        objects[bucket, key] = source.read()

    def download(bucket, key, path):
        working_paths.append(Path(path))
        Path(path).write_bytes(objects[bucket, key])

    def delete(*, Bucket, Key):
        objects.pop((Bucket, Key), None)

    s3.upload_fileobj.side_effect = upload
    s3.download_file.side_effect = download
    s3.delete_object.side_effect = delete
    original_factory = video_storage.create_video_storage
    factory = lambda settings: original_factory(settings, s3_client=s3)
    monkeypatch.setattr(video_storage, "create_video_storage", factory)
    monkeypatch.setattr(uploads, "create_video_storage", factory)
    return s3, objects, working_paths


def make_app(tmp_path, provider):
    return create_app(Settings(
        database_url=f"sqlite:///{tmp_path / 'test.sqlite'}",
        upload_dir=tmp_path / "uploads", audio_dir=tmp_path / "audio",
        frames_dir=tmp_path / "frames", storage_provider=provider,
        aws_s3_bucket="test-bucket",
    ))


def send_video(client):
    return client.post("/api/uploads", files={"file": ("family.mp4", VIDEO, "video/mp4")})


def _finish_inline(coro):
    """Drive this no-I/O handler coroutine without Windows loop sockets."""
    try:
        coro.send(None)
    except StopIteration as result:
        return result.value
    raise AssertionError("Upload handler unexpectedly suspended")


def test_local_upload_handler_persists_metadata_and_surfaces_storage_failure(tmp_path, monkeypatch):
    app = make_app(tmp_path, "local")
    Base.metadata.create_all(app.state.engine)
    settings = app.state.settings
    request = Request({
        "type": "http", "method": "POST", "path": "/api/uploads", "headers": [],
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    })

    class MemoryUpload:
        filename = "family.mp4"
        content_type = "video/mp4"

        def __init__(self):
            self.file = BytesIO(VIDEO)

        async def close(self):
            self.file.close()

    async def inline_threadpool(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(uploads, "run_in_threadpool", inline_threadpool)
    try:
        with app.state.session_factory() as db:
            record = _finish_inline(uploads.upload_video(request, MemoryUpload(), None, db))
            assert record.storage_provider == "local"
            assert record.storage_bucket is None
            assert Path(record.storage_path).is_file()
            stored_id = record.id

        class BrokenStorage:
            def save(self, *args, **kwargs):
                raise RuntimeError("controlled storage failure")

            def delete(self, *args, **kwargs):
                pass

        monkeypatch.setattr(uploads, "create_video_storage", lambda _settings: BrokenStorage())
        with app.state.session_factory() as db:
            with pytest.raises(HTTPException) as error:
                _finish_inline(uploads.upload_video(request, MemoryUpload(), None, db))
            assert error.value.status_code == 500
        with app.state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(Upload)) == 1
            assert db.get(Upload, stored_id) is not None
    finally:
        app.state.engine.dispose()


@pytest.mark.parametrize("provider", ["local", "s3"])
def test_endpoint_persists_and_worker_resolves(tmp_path, monkeypatch, setup_storage, provider):
    s3, objects, working_paths = setup_storage
    app = make_app(tmp_path, provider)
    seen = []

    def probe(path, executable):
        assert path.read_bytes() == VIDEO
        seen.append(path)
        return VideoMetadata(4, 640, 480, 30, False)

    monkeypatch.setattr(preprocessing, "probe_video", probe)
    monkeypatch.setattr(preprocessing, "extract_audio", lambda *args: None)
    monkeypatch.setattr(preprocessing, "sample_frames", lambda *args: [])
    with TestClient(app) as client:
        response = send_video(client)
        assert response.status_code == 201
        body = response.json()
        assert "storage_path" not in body
        with app.state.session_factory() as db:
            record = db.get(Upload, body["id"])
            assert record.storage_provider == provider
            assert record.storage_bucket == ("test-bucket" if provider == "s3" else None)
            path = record.storage_path
            job = Job(upload_id=record.id, status="queued")
            db.add(job)
            db.commit()
            job_id = job.id
        # Selection follows the persisted record, even if the default changes.
        other = Settings(upload_dir=tmp_path / "uploads", storage_provider="local" if provider == "s3" else "s3")
        preprocessing.run_preprocessing(job_id, app.state.session_factory, other)
        with app.state.session_factory() as db:
            assert db.get(Job, job_id).status == "completed"
        if provider == "s3":
            assert objects["test-bucket", path] == VIDEO
            assert working_paths and not working_paths[0].exists()
            s3.delete_object.assert_not_called()
        else:
            assert Path(path).read_bytes() == VIDEO
            assert seen[0].exists()
            s3.upload_fileobj.assert_not_called()


def test_failed_download_then_retry_cleans_working_files(tmp_path, monkeypatch, setup_storage):
    s3, objects, paths = setup_storage
    app = make_app(tmp_path, "s3")
    monkeypatch.setattr(preprocessing, "probe_video", lambda *args: VideoMetadata(4, 640, 480, 30, False))
    monkeypatch.setattr(preprocessing, "extract_audio", lambda *args: None)
    monkeypatch.setattr(preprocessing, "sample_frames", lambda *args: [])
    with TestClient(app) as client:
        body = send_video(client).json()
        original_download = s3.download_file.side_effect

        def fail_download(bucket, key, path):
            paths.append(Path(path))
            Path(path).write_bytes(b"partial")
            raise RuntimeError("download failed")

        s3.download_file.side_effect = fail_download
        with app.state.session_factory() as db:
            job = Job(upload_id=body["id"], status="queued")
            db.add(job)
            db.commit()
            job_id = job.id
        preprocessing.run_preprocessing(job_id, app.state.session_factory, app.state.settings)
        with app.state.session_factory() as db:
            assert db.get(Job, job_id).status == "failed"
        assert not paths[0].exists()
        s3.download_file.side_effect = original_download
        response = client.post(f"/api/jobs/{job_id}/retry", json={"guest_id": body["guest_id"]})
        assert response.status_code == 202
    with app.state.session_factory() as db:
        assert db.get(Job, job_id).status == "completed"
    assert len(paths) == 2 and all(not path.exists() for path in paths)
    assert len(objects) == 1
    s3.delete_object.assert_not_called()


def test_database_failure_rolls_back_and_cleans_new_object(tmp_path, setup_storage):
    s3, objects, _ = setup_storage
    app = make_app(tmp_path, "s3")

    def failing_session():
        with app.state.session_factory() as db:
            def fail():
                raise RuntimeError("commit failed")
            db.commit = fail
            yield db

    app.dependency_overrides[get_session] = failing_session
    with TestClient(app) as client:
        assert send_video(client).status_code == 500
        with app.state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(Upload)) == 0
            assert db.scalar(select(func.count()).select_from(Guest)) == 0
    assert not objects
    s3.delete_object.assert_called_once()


def test_storage_failure_does_not_create_records(tmp_path, setup_storage):
    s3, objects, _ = setup_storage
    s3.upload_fileobj.side_effect = RuntimeError("upload failed")
    app = make_app(tmp_path, "s3")
    with TestClient(app) as client:
        assert send_video(client).status_code == 500
        with app.state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(Upload)) == 0
    assert not objects
    s3.delete_object.assert_not_called()


def test_invalid_upload_never_reaches_s3(tmp_path, setup_storage):
    s3, _, _ = setup_storage
    app = make_app(tmp_path, "s3")
    with TestClient(app) as client:
        response = client.post("/api/uploads", files={"file": ("bad.mp4", b"invalid", "video/mp4")})
        assert response.status_code == 415
    s3.upload_fileobj.assert_not_called()
