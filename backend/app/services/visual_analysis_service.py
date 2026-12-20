"""Frame selection, image preparation, and grounded Nova Lite observations."""
import json
from pathlib import Path
from typing import Any
import cv2
import numpy as np
from pydantic import ValidationError
from app.schemas.visual_analysis import VisualObservation

from app.services.frame_only_service import FRAMES_ONLY_MODEL_ID

VALID_VISUAL_ANALYSIS_PROVIDERS = {"ollama", "aws_bedrock", "demo", "frames_only"}


def visual_model_id(settings, provider: str) -> str:
    if provider == "frames_only":
        return FRAMES_ONLY_MODEL_ID
    if provider == "demo":
        from app.services.demo_service import DEMO_VISUAL_MODEL_ID
        return DEMO_VISUAL_MODEL_ID
    if provider == "ollama":
        return settings.ollama_vision_model
    if provider == "aws_bedrock":
        return settings.aws_bedrock_model_id
    raise VisualAnalysisConfigurationError("Unknown visual analysis provider")


class VisualAnalysisError(RuntimeError):
    pass

class VisualAnalysisConfigurationError(VisualAnalysisError):
    pass

class BedrockConfigurationError(VisualAnalysisConfigurationError):
    pass

class FramePreparationError(VisualAnalysisError):
    pass


def resolve_visual_analysis_provider(settings) -> str:
    if hasattr(settings, "resolved_visual_analysis_provider"):
        provider = settings.resolved_visual_analysis_provider()
    elif getattr(settings, "visual_analysis_provider", None):
        provider = str(settings.visual_analysis_provider).strip().lower()
    else:
        provider = "ollama" if getattr(settings, "local_demo_mode", False) else "aws_bedrock"
    if provider not in VALID_VISUAL_ANALYSIS_PROVIDERS:
        raise VisualAnalysisConfigurationError(
            f"VISUAL_ANALYSIS_PROVIDER must be one of {', '.join(sorted(VALID_VISUAL_ANALYSIS_PROVIDERS))}"
        )
    return provider


def validate_visual_analysis_settings(settings) -> str:
    provider = resolve_visual_analysis_provider(settings)
    if provider in {"demo", "frames_only"}:
        return provider
    if provider == "ollama":
        from app.services.ollama_vision_service import validate_ollama_settings

        validate_ollama_settings(settings)
        return provider
    validate_bedrock_settings(settings)
    return provider


def validate_bedrock_settings(settings) -> None:
    visual_provider = (
        settings.resolved_visual_analysis_provider()
        if hasattr(settings, "resolved_visual_analysis_provider")
        else ("demo" if getattr(settings, "local_demo_mode", False) else "aws_bedrock")
    )
    recipe_provider = (
        settings.resolved_recipe_generation_provider()
        if hasattr(settings, "resolved_recipe_generation_provider")
        else ("demo" if getattr(settings, "local_demo_mode", False) else "aws_strands")
    )
    if visual_provider != "aws_bedrock" and recipe_provider != "aws_strands":
        return
    if not settings.aws_region:
        raise BedrockConfigurationError("AWS_REGION is required to start visual analysis")
    if not settings.aws_bedrock_model_id:
        raise BedrockConfigurationError("AWS_BEDROCK_MODEL_ID is required to start visual analysis")
    if settings.aws_bedrock_max_frames < 1 or settings.aws_bedrock_max_frames > 100:
        raise BedrockConfigurationError("AWS_BEDROCK_MAX_FRAMES must be between 1 and 100")
    if settings.aws_bedrock_max_image_bytes < 1024 or settings.aws_bedrock_max_image_bytes > 20 * 1024 * 1024:
        raise BedrockConfigurationError("AWS_BEDROCK_MAX_IMAGE_BYTES must be between 1 KiB and 20 MiB")
    if settings.aws_bedrock_max_image_dimension < 64 or settings.aws_bedrock_max_image_dimension > 8000:
        raise BedrockConfigurationError("AWS_BEDROCK_MAX_IMAGE_DIMENSION must be between 64 and 8000")
    if settings.aws_bedrock_min_frame_gap_seconds < 0:
        raise BedrockConfigurationError("AWS_BEDROCK_MIN_FRAME_GAP_SECONDS cannot be negative")
    if not 0 <= settings.aws_bedrock_duplicate_threshold <= 1:
        raise BedrockConfigurationError("AWS_BEDROCK_DUPLICATE_THRESHOLD must be between 0 and 1")


def _image_dimensions(path: Path, max_source_bytes: int = 50 * 1024 * 1024) -> tuple[int, int]:
    if not path.is_file():
        raise FramePreparationError(f"Sampled frame is missing: {path.name}")
    if path.stat().st_size > max_source_bytes:
        raise FramePreparationError("Sampled frame exceeds the safe source image size limit")
    data = path.read_bytes()
    if not data.startswith(b"\xff\xd8"):
        raise FramePreparationError("Sampled frame must be a readable JPEG image")
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    offset = 2
    while offset + 4 < len(data):
        marker_start = data.find(b"\xff", offset)
        if marker_start < 0 or marker_start + 3 >= len(data):
            break
        marker_offset = marker_start + 1
        while marker_offset < len(data) and data[marker_offset] == 0xFF:
            marker_offset += 1
        if marker_offset >= len(data):
            break
        marker = data[marker_offset]
        if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
            offset = marker_offset + 1
            continue
        length_offset = marker_offset + 1
        if length_offset + 1 >= len(data):
            break
        segment_length = int.from_bytes(data[length_offset:length_offset + 2], "big")
        if segment_length < 2:
            break
        if marker in sof_markers and length_offset + 7 < len(data):
            height = int.from_bytes(data[length_offset + 3:length_offset + 5], "big")
            width = int.from_bytes(data[length_offset + 5:length_offset + 7], "big")
            if width < 1 or height < 1 or width * height > 40_000_000:
                raise FramePreparationError("Sampled frame dimensions exceed the safe image pixel limit")
            return width, height
        if marker == 0xDA:
            break
        offset = length_offset + segment_length
    raise FramePreparationError("Could not safely read sampled JPEG dimensions")


def _fingerprint(path: Path) -> np.ndarray:
    _image_dimensions(path)
    image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise FramePreparationError(f"Sampled frame is not a readable image: {path.name}")
    return cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA)


def select_frames(frames: list[dict[str, Any]], *, max_frames: int, min_gap_seconds: float = 1.0, duplicate_threshold: float = 0.012) -> list[dict[str, Any]]:
    if max_frames < 1:
        raise ValueError("max_frames must be positive")
    ordered = sorted(frames, key=lambda frame: float(frame["timestamp_seconds"]))
    unique: list[dict[str, Any]] = []
    fingerprints: list[np.ndarray] = []
    for frame in ordered:
        timestamp = float(frame["timestamp_seconds"])
        if timestamp < 0:
            raise FramePreparationError("Frame timestamps must be non-negative")
        if unique and timestamp - float(unique[-1]["timestamp_seconds"]) < min_gap_seconds:
            continue
        path = Path(frame["path"])
        fingerprint = _fingerprint(path)
        if any(float(np.mean(np.abs(fingerprint.astype(np.int16) - prior.astype(np.int16)))) / 255 <= duplicate_threshold for prior in fingerprints):
            continue
        unique.append({"timestamp_seconds": timestamp, "path": str(path)})
        fingerprints.append(fingerprint)
    if len(unique) <= max_frames:
        return unique
    if max_frames == 1:
        indices = [len(unique) // 2]
    else:
        indices = [round(index * (len(unique) - 1) / (max_frames - 1)) for index in range(max_frames)]
    return [unique[index] for index in indices]


def prepare_frame_image(path: Path, *, max_dimension: int = 1280, max_bytes: int = 4 * 1024 * 1024, max_source_bytes: int = 50 * 1024 * 1024) -> bytes:
    _image_dimensions(path, max_source_bytes)
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise FramePreparationError(f"Sampled frame is not a readable image: {path.name}")
    height, width = image.shape[:2]
    scale = min(1.0, max_dimension / max(height, width))
    while scale >= 0.05:
        resized = image if scale == 1 else cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
        for quality in (88, 78, 68, 58, 48):
            ok, encoded = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if ok and encoded.nbytes <= max_bytes:
                return encoded.tobytes()
        scale *= 0.75
    raise FramePreparationError("Could not resize sampled frame below the configured Bedrock image limit")


PROMPT = """Inspect only this single sampled cooking-video frame. Describe evidence visible in this image, not what may have happened before or after. Do not infer exact quantities, temperature, cooking time, hidden ingredients, or unseen actions. If an action, ingredient, or state is unclear, say "unknown" or put the uncertainty in the uncertainty field. Keep evidence concrete and concise. Confidence is optional and must be omitted when you cannot estimate it. Return exactly one JSON object with keys: action (string), visible_ingredients (array of strings), visual_state (string), texture_changes (array of strings), visual_evidence (array of concrete visible cues), confidence (number 0..1 or null), uncertainty (string or null). Do not return instructions, recipe text, markdown, or a timestamp. Server timestamp for this frame: {timestamp:.3f} seconds; timestamp is metadata and must not be guessed."""


def parse_observation(text: str) -> VisualObservation:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.lower().startswith("json"):
            candidate = candidate[4:].strip()
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end <= start:
            raise VisualAnalysisError("Bedrock response did not contain a JSON observation")
        try:
            data = json.loads(candidate[start:end + 1])
        except json.JSONDecodeError as exc:
            raise VisualAnalysisError("Bedrock returned malformed observation JSON") from exc
    try:
        return VisualObservation.model_validate(data)
    except ValidationError as exc:
        raise VisualAnalysisError(f"Bedrock observation did not match the required schema: {exc.errors()[0]['msg']}") from exc


def analyze_frame(client, *, model_id: str, image_bytes: bytes, timestamp_seconds: float) -> VisualObservation:
    try:
        response = client.converse(
            modelId=model_id,
            system=[{"text": "You are a careful visual observer. Report only what is visible and clearly distinguish uncertainty."}],
            messages=[{"role": "user", "content": [
                {"text": PROMPT.format(timestamp=timestamp_seconds)},
                {"image": {"format": "jpeg", "source": {"bytes": image_bytes}}},
            ]}],
            inferenceConfig={"maxTokens": 350, "temperature": 0.1},
        )
    except Exception as exc:
        response_data = getattr(exc, "response", {}).get("Error", {})
        code = response_data.get("Code", "")
        message = response_data.get("Message", str(exc))
        if code in {"AccessDeniedException", "ResourceNotFoundException", "ValidationException"}:
            raise BedrockConfigurationError(f"Bedrock model {model_id} is unavailable or not enabled in AWS_REGION: {message}") from exc
        raise VisualAnalysisError(f"Bedrock visual analysis request failed ({code or exc.__class__.__name__}): {message}") from exc
    content = response.get("output", {}).get("message", {}).get("content", [])
    text = next((block["text"] for block in content if "text" in block), None)
    if not text:
        raise VisualAnalysisError("Bedrock returned no text observation")
    return parse_observation(text)
