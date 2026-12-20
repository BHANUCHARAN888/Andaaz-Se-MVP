"""Resolve persisted local artifact references and legacy media paths."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
from typing import Iterator

from app.core.config import Settings
from app.services.derived_artifact_storage import ArtifactCorruptError, ArtifactNotFoundError
from app.services.derived_storage_factory import derived_storage_for_result
from app.services.frame_only_service import available_frames, sampled_frame_references


@contextmanager
def resolve_audio(result: dict, settings: Settings) -> Iterator[Path]:
    artifact = result.get("audio_artifact")
    if artifact is not None:
        if not isinstance(artifact, dict) or not artifact.get("artifact_id"):
            raise ArtifactNotFoundError("Extracted audio artifact reference is invalid")
        storage = derived_storage_for_result(settings, result)
        if storage.get_metadata(artifact["artifact_id"]).kind != "audio":
            raise ArtifactCorruptError("Extracted audio reference has the wrong artifact type")
        with storage.resolve(artifact["artifact_id"]) as path:
            yield path
        return
    value = result.get("audio_path")
    if not value:
        raise ArtifactNotFoundError("Preprocessed job has no extracted audio")
    path = Path(value).resolve()
    if not path.is_file() or not path.is_relative_to(Path(settings.audio_dir).resolve()):
        raise ArtifactNotFoundError("Extracted audio file is missing or outside configured audio storage")
    yield path


@contextmanager
def resolve_job_frames(result: dict, settings: Settings, *, recorded: bool = False) -> Iterator[list[dict]]:
    """Resolve stored frames for the duration of a downstream stage."""
    frames = result.get("frames") or []
    if not frames:
        raise ValueError("This job has no sampled frames; retry video preprocessing")
    indices = set(result.get("frame_only_indices") or []) if recorded else None
    storage = derived_storage_for_result(settings, result)
    legacy = {f["frame_index"]: f for f in available_frames(frames, settings.frames_dir)}
    resolved = []
    with ExitStack() as stack:
        for index, frame in enumerate(frames):
            if indices is not None and index not in indices:
                continue
            if not isinstance(frame, dict):
                continue
            if "artifact_id" in frame:
                metadata = storage.get_metadata(frame["artifact_id"])
                if (metadata.kind != "frame" or metadata.frame_index != index
                        or metadata.timestamp_seconds != frame.get("timestamp_seconds")):
                    raise ArtifactCorruptError("Sampled frame metadata does not match its artifact")
                path = stack.enter_context(storage.resolve(metadata.artifact_id))
                resolved.append({"frame_index": index, "timestamp_seconds": metadata.timestamp_seconds, "path": str(path)})
            elif index in legacy:
                resolved.append(legacy[index])
        if not resolved:
            raise ValueError("No usable sampled frame files are available; retry video preprocessing")
        yield resolved
