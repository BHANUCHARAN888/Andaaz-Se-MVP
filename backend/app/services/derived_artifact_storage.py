"""Persistent local audio and frame artifacts. No pipeline integration is required."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Iterable, Iterator, Literal, TYPE_CHECKING
from uuid import UUID, uuid4

if TYPE_CHECKING:
    from app.core.config import Settings

ArtifactKind = Literal["audio", "frame"]
_TYPES = {
    "audio": {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
              ".flac": "audio/flac", ".ogg": "audio/ogg"},
    "frame": {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"},
}


class ArtifactStorageError(RuntimeError):
    """A local artifact operation failed."""


class ArtifactNotFoundError(ArtifactStorageError):
    """The requested artifact is missing."""


class ArtifactCorruptError(ArtifactStorageError):
    """Stored artifact data does not match its metadata."""


@dataclass(frozen=True)
class ArtifactMetadata:
    artifact_id: str
    kind: ArtifactKind
    content_type: str
    extension: str
    size_bytes: int
    sha256: str
    collection_id: str | None = None
    frame_index: int | None = None
    timestamp_seconds: float | None = None


def _identifier(value: str | UUID) -> str:
    return str(UUID(str(value)))


class LocalDerivedArtifactStorage:
    """Store generated artifacts beneath a configured local storage root.

    The returned local path belongs to this service and remains available until
    explicitly deleted. This service is intended for a trusted local directory.
    """

    def __init__(self, storage_root: Path):
        self.root = Path(storage_root) / "derived-artifacts"

    @classmethod
    def from_settings(cls, settings: Settings) -> LocalDerivedArtifactStorage:
        return cls(Path(settings.upload_dir).parent)

    def _directory(self, artifact_id: str | UUID) -> Path:
        return self.root / _identifier(artifact_id)

    def _store(self, source: Path, kind: ArtifactKind, *, collection_id: str | None = None,
               frame_index: int | None = None, timestamp_seconds: float | None = None) -> ArtifactMetadata:
        source = Path(source)
        extension = source.suffix.lower()
        content_type = _TYPES[kind].get(extension)
        if not content_type:
            raise ValueError(f"Unsupported {kind} file extension")
        artifact_id = str(uuid4())
        directory = self._directory(artifact_id)
        payload = directory / ("content" + extension)
        manifest = directory / "metadata.json"
        created = False
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            directory.mkdir()
            created = True
            digest = hashlib.sha256()
            size = 0
            with source.open("rb") as incoming, payload.open("xb") as output:
                while chunk := incoming.read(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            metadata = ArtifactMetadata(artifact_id, kind, content_type, extension, size,
                                        digest.hexdigest(), collection_id, frame_index, timestamp_seconds)
            with manifest.open("x", encoding="utf-8") as output:
                json.dump(asdict(metadata), output)
            return metadata
        except (OSError, ValueError) as exc:
            if created:
                payload.unlink(missing_ok=True)
                manifest.unlink(missing_ok=True)
                directory.rmdir()
            raise ArtifactStorageError(f"Could not store {kind} artifact") from exc

    def store_audio(self, source: Path) -> ArtifactMetadata:
        return self._store(source, "audio")

    def store_frames(self, frames: Iterable[tuple[Path, float]]) -> list[ArtifactMetadata]:
        collection_id = str(uuid4())
        stored: list[ArtifactMetadata] = []
        try:
            for index, (source, timestamp) in enumerate(frames):
                if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp) or timestamp < 0:
                    raise ValueError("Frame timestamp must be finite and nonnegative")
                stored.append(self._store(source, "frame", collection_id=collection_id,
                                          frame_index=index, timestamp_seconds=float(timestamp)))
        except Exception:
            for item in stored:
                self.delete(item.artifact_id)
            raise
        return stored

    def get_metadata(self, artifact_id: str | UUID) -> ArtifactMetadata:
        directory = self._directory(artifact_id)
        try:
            with (directory / "metadata.json").open(encoding="utf-8") as source:
                data = json.load(source)
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError("Artifact was not found") from exc
        except (OSError, ValueError) as exc:
            raise ArtifactCorruptError("Artifact metadata could not be read") from exc
        try:
            metadata = ArtifactMetadata(**data)
            if metadata.artifact_id != directory.name or metadata.extension not in _TYPES.get(metadata.kind, {}):
                raise ValueError("Invalid artifact metadata")
            if metadata.content_type != _TYPES[metadata.kind][metadata.extension]:
                raise ValueError("Invalid artifact content type")
            return metadata
        except (TypeError, ValueError, KeyError) as exc:
            raise ArtifactCorruptError("Artifact metadata is invalid") from exc

    def _payload(self, metadata: ArtifactMetadata) -> Path:
        return self._directory(metadata.artifact_id) / ("content" + metadata.extension)

    def exists(self, artifact_id: str | UUID) -> bool:
        try:
            return self._payload(self.get_metadata(artifact_id)).is_file()
        except ArtifactNotFoundError:
            return False

    @contextmanager
    def resolve(self, artifact_id: str | UUID) -> Iterator[Path]:
        metadata = self.get_metadata(artifact_id)
        path = self._payload(metadata)
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError("Artifact content was not found") from exc
        except OSError as exc:
            raise ArtifactStorageError("Could not read artifact content") from exc
        if size != metadata.size_bytes or digest.hexdigest() != metadata.sha256:
            raise ArtifactCorruptError("Artifact content does not match its metadata")
        yield path

    def delete(self, artifact_id: str | UUID) -> None:
        metadata = self.get_metadata(artifact_id)
        directory = self._directory(metadata.artifact_id)
        try:
            self._payload(metadata).unlink(missing_ok=True)
            (directory / "metadata.json").unlink()
            directory.rmdir()
        except OSError as exc:
            raise ArtifactStorageError("Could not delete artifact") from exc
