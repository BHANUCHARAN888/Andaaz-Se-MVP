"""Original-video storage adapters."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
import shutil
from tempfile import TemporaryDirectory
from typing import BinaryIO, Iterator, Literal, Protocol
from uuid import UUID, uuid4

from app.core.config import Settings


@dataclass(frozen=True)
class StorageLocation:
    provider: Literal["local", "s3"]
    path: str
    bucket: str | None = None

    def __post_init__(self) -> None:
        if self.provider not in {"local", "s3"} or not self.path:
            raise ValueError("Invalid storage location")
        if (self.provider == "s3") != bool(self.bucket):
            raise ValueError("Only S3 locations require a bucket")


class VideoStorage(Protocol):
    def save(self, source: BinaryIO, filename: str, content_type: str, *, object_id: UUID | None = None) -> StorageLocation: ...
    def resolve(self, location: StorageLocation): ...
    def delete(self, location: StorageLocation) -> None: ...


def _suffix(filename: str) -> str:
    return Path(filename).suffix.lower()


class LocalVideoStorage:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def _path(self, location: StorageLocation) -> Path:
        if location.provider != "local":
            raise ValueError("Expected a local storage location")
        path = Path(location.path).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Video is outside the local storage directory")
        return path

    def save(self, source: BinaryIO, filename: str, content_type: str, *, object_id: UUID | None = None) -> StorageLocation:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{object_id or uuid4()}{_suffix(filename)}"
        with path.open("xb") as output:
            try:
                shutil.copyfileobj(source, output)
            except Exception:
                output.close()
                path.unlink(missing_ok=True)
                raise
        return StorageLocation("local", str(path))

    @contextmanager
    def resolve(self, location: StorageLocation) -> Iterator[Path]:
        path = self._path(location)
        if not path.is_file():
            raise FileNotFoundError(path)
        yield path

    def delete(self, location: StorageLocation) -> None:
        self._path(location).unlink(missing_ok=True)


class S3VideoStorage:
    def __init__(self, client, bucket: str):
        if not bucket:
            raise ValueError("AWS_S3_BUCKET is required for S3 video storage")
        self.client = client
        self.bucket = bucket

    def save(self, source: BinaryIO, filename: str, content_type: str, *, object_id: UUID | None = None) -> StorageLocation:
        key = f"videos/{object_id or uuid4()}{_suffix(filename)}"
        self.client.upload_fileobj(source, self.bucket, key, ExtraArgs={"ContentType": content_type})
        return StorageLocation("s3", key, self.bucket)

    @contextmanager
    def resolve(self, location: StorageLocation) -> Iterator[Path]:
        if location.provider != "s3" or not location.bucket:
            raise ValueError("Expected an S3 storage location")
        with TemporaryDirectory(prefix="andaaz-video-") as directory:
            path = Path(directory) / f"video{PurePosixPath(location.path).suffix}"
            self.client.download_file(location.bucket, location.path, str(path))
            yield path

    def delete(self, location: StorageLocation) -> None:
        if location.provider != "s3" or not location.bucket:
            raise ValueError("Expected an S3 storage location")
        self.client.delete_object(Bucket=location.bucket, Key=location.path)


def create_video_storage(settings: Settings, *, s3_client=None) -> VideoStorage:
    if settings.storage_provider == "local":
        return LocalVideoStorage(settings.upload_dir)
    if settings.storage_provider == "s3":
        if not settings.aws_s3_bucket:
            raise ValueError("AWS_S3_BUCKET is required for S3 video storage")
        if s3_client is None:
            import boto3

            s3_client = boto3.Session(region_name=settings.aws_region).client("s3")
        return S3VideoStorage(s3_client, settings.aws_s3_bucket)
    raise ValueError("STORAGE_PROVIDER must be local or s3")


def storage_location_from_upload(upload) -> StorageLocation:
    # Legacy rows are local. Never infer an S3 location from a path alone.
    return StorageLocation(upload.storage_provider or "local", upload.storage_path, upload.storage_bucket)


def create_video_storage_for_location(settings: Settings, location: StorageLocation) -> VideoStorage:
    return create_video_storage(replace(settings, storage_provider=location.provider,
                                        aws_s3_bucket=location.bucket if location.provider == "s3" else settings.aws_s3_bucket))
