"""References to sampled frames without semantic visual observations."""
import math
from pathlib import Path

FRAMES_ONLY_MODEL_ID = "frames-only-v1"


def is_frames_only(analysis) -> bool:
    return analysis is not None and analysis.model_id == FRAMES_ONLY_MODEL_ID


def sampled_frame_references(frames: list[dict]) -> list[dict]:
    """Keep original indices so references continue to identify the stored frames."""
    result = []
    for index, frame in enumerate(frames):
        if not isinstance(frame, dict):
            continue
        timestamp = frame.get("timestamp_seconds")
        path = frame.get("path")
        if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                or not math.isfinite(timestamp) or timestamp < 0):
            continue
        if isinstance(path, str) and path:
            result.append({"frame_index": index, "timestamp_seconds": float(timestamp), "path": path})
        elif isinstance(frame.get("artifact_id"), str) and frame["artifact_id"]:
            result.append({"frame_index": index, "timestamp_seconds": float(timestamp), "artifact_id": frame["artifact_id"]})
    return result


def available_frames(frames: list[dict], root: Path) -> list[dict]:
    """Return existing files inside the configured frame directory."""
    root = Path(root).resolve()
    result = []
    for frame in sampled_frame_references(frames):
        if "path" not in frame:
            continue
        try:
            path = Path(frame["path"]).resolve()
            if path.is_relative_to(root) and path.is_file():
                result.append({**frame, "path": str(path)})
        except (OSError, ValueError):
            continue
    return result


def require_available_frames(frames: list[dict], root: Path) -> list[dict]:
    result = available_frames(frames, root)
    if not result:
        raise ValueError("No usable sampled frame files are available; retry video preprocessing")
    return result


def require_recorded_frames(result: dict, root: Path) -> list[dict]:
    """Recheck the references accepted by the completed frame-only stage."""
    indices = set(result.get("frame_only_indices") or [])
    frames = [frame for frame in available_frames(result.get("frames") or [], root)
              if frame["frame_index"] in indices]
    if not frames:
        raise ValueError("No usable sampled frame files remain; retry video preprocessing")
    return frames
