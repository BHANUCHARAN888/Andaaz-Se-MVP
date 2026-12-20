"""S3-backed derived artifacts using the existing S3 client interface."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterable, Iterator
from uuid import UUID

from app.services.derived_artifact_storage import (
    ArtifactCorruptError, ArtifactMetadata, ArtifactNotFoundError, ArtifactStorageError,
    LocalDerivedArtifactStorage, _identifier, _TYPES,
)


def _missing(exc: Exception) -> bool:
    response = getattr(exc, "response", {})
    return str(response.get("Error", {}).get("Code", "")) in {"404", "NoSuchKey", "NotFound"}


def _failure(exc: Exception, operation: str) -> ArtifactStorageError:
    if _missing(exc):
        return ArtifactNotFoundError("Artifact was not found")
    return ArtifactStorageError(f"Could not {operation} derived artifact in S3")


class S3DerivedArtifactStorage(LocalDerivedArtifactStorage):
    """Persist payloads and manifests in the configured bucket."""

    def __init__(self, client, bucket: str):
        if not bucket:
            raise ValueError("AWS_S3_BUCKET is required for S3 derived storage")
        self.client = client
        self.bucket = bucket

    def _key(self, artifact_id: str | UUID, name: str) -> str:
        return f"derived-artifacts/{_identifier(artifact_id)}/{name}"

    def _collection_key(self, collection_id: str | UUID) -> str:
        return f"derived-artifacts/collections/{_identifier(collection_id)}.json"

    def _store(self, source: Path, kind, *, collection_id=None, frame_index=None,
               timestamp_seconds=None) -> ArtifactMetadata:
        source = Path(source)
        extension = source.suffix.lower()
        content_type = _TYPES[kind].get(extension)
        if not content_type:
            raise ValueError(f"Unsupported {kind} file extension")
        from uuid import uuid4
        artifact_id = str(uuid4())
        payload = self._key(artifact_id, "content" + extension)
        manifest = self._key(artifact_id, "metadata.json")
        try:
            digest = hashlib.sha256()
            size = 0
            with source.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
            metadata = ArtifactMetadata(artifact_id, kind, content_type, extension, size,
                                        digest.hexdigest(), collection_id, frame_index, timestamp_seconds)
            self.client.upload_file(str(source), self.bucket, payload, ExtraArgs={
                "ContentType": content_type, "Metadata": {"sha256": metadata.sha256}})
            self.client.put_object(Bucket=self.bucket, Key=manifest,
                                   Body=json.dumps(asdict(metadata)).encode("utf-8"), ContentType="application/json")
            return metadata
        except Exception as exc:
            # These keys were generated for this attempt only.
            for key in (payload, manifest):
                try:
                    self.client.delete_object(Bucket=self.bucket, Key=key)
                except Exception:
                    pass
            raise _failure(exc, f"store {kind}") from exc

    def _read_json(self, key: str):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                raw = body.read(65537)
            finally:
                body.close()
        except Exception as exc:
            raise _failure(exc, "read metadata for") from exc
        try:
            if len(raw) > 65536:
                raise ValueError("Manifest too large")
            return json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ArtifactCorruptError("Artifact metadata is invalid") from exc

    def get_metadata(self, artifact_id: str | UUID) -> ArtifactMetadata:
        identifier = _identifier(artifact_id)
        data = self._read_json(self._key(identifier, "metadata.json"))
        try:
            item = ArtifactMetadata(**data)
            if (item.artifact_id != identifier or item.extension not in _TYPES.get(item.kind, {})
                    or item.content_type != _TYPES[item.kind][item.extension]):
                raise ValueError("Invalid metadata")
            return item
        except (TypeError, ValueError, KeyError) as exc:
            raise ArtifactCorruptError("Artifact metadata is invalid") from exc

    def exists(self, artifact_id: str | UUID) -> bool:
        try:
            item = self.get_metadata(artifact_id)
            self.client.head_object(Bucket=self.bucket, Key=self._key(item.artifact_id, "content" + item.extension))
            return True
        except ArtifactNotFoundError:
            return False
        except Exception as exc:
            if _missing(exc):
                return False
            raise _failure(exc, "check") from exc

    @contextmanager
    def resolve(self, artifact_id: str | UUID) -> Iterator[Path]:
        item = self.get_metadata(artifact_id)
        with TemporaryDirectory(prefix="andaaz-derived-") as directory:
            path = Path(directory) / ("content" + item.extension)
            try:
                key = self._key(item.artifact_id, path.name)
                self.client.head_object(Bucket=self.bucket, Key=key)
                self.client.download_file(self.bucket, key, str(path))
            except Exception as exc:
                raise _failure(exc, "download") from exc
            digest = hashlib.sha256()
            size = 0
            try:
                with path.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
            except OSError as exc:
                raise ArtifactStorageError("Could not read downloaded artifact") from exc
            if size != item.size_bytes or digest.hexdigest() != item.sha256:
                raise ArtifactCorruptError("Artifact content does not match its metadata")
            yield path

    def delete(self, artifact_id: str | UUID) -> None:
        item = self.get_metadata(artifact_id)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(item.artifact_id, "content" + item.extension))
            self.client.delete_object(Bucket=self.bucket, Key=self._key(item.artifact_id, "metadata.json"))
        except Exception as exc:
            raise _failure(exc, "delete") from exc

    def store_frames(self, frames: Iterable[tuple[Path, float]]) -> list[ArtifactMetadata]:
        items = super().store_frames(frames)
        if not items:
            return items
        collection_id = items[0].collection_id
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._collection_key(collection_id),
                Body=json.dumps({"collection_id": collection_id,
                                 "artifact_ids": [i.artifact_id for i in items]}).encode("utf-8"),
                ContentType="application/json")
        except Exception as exc:
            for item in items:
                try:
                    self.delete(item.artifact_id)
                except ArtifactStorageError:
                    pass
            raise _failure(exc, "store collection metadata for") from exc
        return items

    def delete_collection(self, collection_id: str | UUID) -> None:
        identifier = _identifier(collection_id)
        key = self._collection_key(identifier)
        manifest = self._read_json(key)
        if not isinstance(manifest, dict) or manifest.get("collection_id") != identifier or not isinstance(manifest.get("artifact_ids"), list):
            raise ArtifactCorruptError("Artifact collection metadata is invalid")
        try:
            identifiers = [_identifier(value) for value in manifest["artifact_ids"]]
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("Duplicate collection members")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ArtifactCorruptError("Artifact collection metadata is invalid") from exc
        members = []
        for artifact_id in identifiers:
            try:
                item = self.get_metadata(artifact_id)
            except ArtifactNotFoundError:
                continue  # A previous cleanup may already have removed it.
            if item.kind != "frame" or item.collection_id != identifier:
                raise ArtifactCorruptError("Artifact does not belong to the collection")
            members.append(item.artifact_id)
        for artifact_id in members:
            self.delete(artifact_id)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            raise _failure(exc, "delete collection for") from exc
