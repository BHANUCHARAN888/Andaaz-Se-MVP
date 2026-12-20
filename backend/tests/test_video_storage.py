from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import inspect, text

from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app.main import migrate_sqlite_schema
from app.services.video_storage import (
    LocalVideoStorage,
    S3VideoStorage,
    StorageLocation,
    create_video_storage,
)


def test_local_round_trip_and_delete(tmp_path):
    storage = LocalVideoStorage(tmp_path / "uploads")
    location = storage.save(BytesIO(b"video"), "family.mp4", "video/mp4")
    assert location.provider == "local"
    assert location.bucket is None
    with storage.resolve(location) as path:
        assert path.read_bytes() == b"video"
    assert path.exists()
    storage.delete(location)
    assert not path.exists()


def test_local_missing_and_wrong_provider(tmp_path):
    storage = LocalVideoStorage(tmp_path)
    with pytest.raises(FileNotFoundError):
        with storage.resolve(StorageLocation("local", str(tmp_path / "missing.mp4"))):
            pass
    with pytest.raises(ValueError):
        storage.delete(StorageLocation("s3", "videos/example.mp4", "bucket"))


def test_s3_round_trip_uses_mock_and_cleans_working_file():
    client = Mock()
    client.download_file.side_effect = lambda bucket, key, path: Path(path).write_bytes(b"video")
    storage = S3VideoStorage(client, "test-bucket")
    source = BytesIO(b"video")
    location = storage.save(source, "family.mp4", "video/mp4")
    assert location.provider == "s3"
    assert location.bucket == "test-bucket"
    assert location.path.startswith("videos/") and location.path.endswith(".mp4")
    client.upload_fileobj.assert_called_once_with(
        source, "test-bucket", location.path, ExtraArgs={"ContentType": "video/mp4"}
    )
    with storage.resolve(location) as path:
        assert path.read_bytes() == b"video"
        client.download_file.assert_called_once_with("test-bucket", location.path, str(path))
    assert not path.exists()
    storage.delete(location)
    client.delete_object.assert_called_once_with(Bucket="test-bucket", Key=location.path)


def test_s3_failures_propagate():
    client = Mock()
    client.upload_fileobj.side_effect = RuntimeError("upload failed")
    storage = S3VideoStorage(client, "test-bucket")
    with pytest.raises(RuntimeError, match="upload failed"):
        storage.save(BytesIO(b"x"), "x.mp4", "video/mp4")
    client.download_file.side_effect = RuntimeError("download failed")
    with pytest.raises(RuntimeError, match="download failed"):
        with storage.resolve(StorageLocation("s3", "videos/x.mp4", "test-bucket")):
            pass


def test_factory_defaults_and_configuration(tmp_path):
    assert isinstance(create_video_storage(Settings(upload_dir=tmp_path)), LocalVideoStorage)
    client = Mock()
    assert isinstance(create_video_storage(Settings(storage_provider="s3", aws_s3_bucket="test-bucket"), s3_client=client), S3VideoStorage)
    with pytest.raises(ValueError, match="AWS_S3_BUCKET"):
        create_video_storage(Settings(storage_provider="s3"), s3_client=client)
    with pytest.raises(ValueError, match="STORAGE_PROVIDER"):
        create_video_storage(Settings(storage_provider="unknown"))


def test_existing_uploads_migrate_to_local(tmp_path):
    engine, _ = create_database(f"sqlite:///{tmp_path / 'legacy.sqlite'}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE uploads DROP COLUMN storage_provider"))
            connection.execute(text("ALTER TABLE uploads DROP COLUMN storage_bucket"))
            connection.execute(text(
                "INSERT INTO uploads (id, filename, content_type, size_bytes, storage_path, status) "
                "VALUES ('legacy', 'x.mp4', 'video/mp4', 1, 'old.mp4', 'RECEIVED')"
            ))
        migrate_sqlite_schema(engine)
        migrate_sqlite_schema(engine)
        columns = {column["name"] for column in inspect(engine).get_columns("uploads")}
        assert {"storage_provider", "storage_bucket"} <= columns
        with engine.connect() as connection:
            row = connection.execute(text("SELECT storage_provider, storage_bucket, storage_path FROM uploads WHERE id='legacy'")).one()
            assert tuple(row) == ("local", None, "old.mp4")
    finally:
        engine.dispose()
