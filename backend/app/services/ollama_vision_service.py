"""Local Ollama vision-language analysis over extracted cooking-video frames."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any
import httpx
from pydantic import ValidationError

from app.schemas.visual_analysis import VisualObservation
from app.services.visual_analysis_service import (
    VisualAnalysisConfigurationError,
    VisualAnalysisError,
    parse_observation,
    prepare_frame_image,
)

logger = logging.getLogger(__name__)

OLLAMA_VISION_PROMPT = """Inspect only this single cooking-video frame ({frame_name}, timestamp {timestamp:.3f}s).
Report strictly what is visible in this image. Never invent quantities, temperatures, cooking times, hidden ingredients, or unseen actions, and never present guesses as observed facts.
Identify:
- action: the visible cooking action (or "unknown" if unclear)
- visible_ingredients: array of only clearly visible ingredients
- visual_state: visible utensils/cookware, food colour, texture, and consistency in this frame
- texture_changes: array of observable texture or consistency cues visible in this frame (e.g., bubbling, browning, thickening, glossy sheen)
- visual_evidence: array of concrete visible cues from this frame (referencing visible food, colour/texture, and cookware/utensils)
- confidence: float 0..1 only when visually supported, or null when uncertain
- uncertainty: explain any ambiguity, blur, occlusion, or unclear identity/state, or null if clear
Return exactly one JSON object matching these keys with no markdown or extra fields."""


class OllamaConfigurationError(VisualAnalysisConfigurationError):
    pass


class OllamaUnavailableError(VisualAnalysisError):
    pass


def validate_ollama_settings(settings) -> None:
    """Validate local Ollama visual-analysis settings without requiring AWS config."""
    base_url = (getattr(settings, "ollama_base_url", "") or "").strip()
    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise OllamaConfigurationError("OLLAMA_BASE_URL must start with http:// or https://")
    model = (getattr(settings, "ollama_vision_model", "") or "").strip()
    if not model:
        raise OllamaConfigurationError("OLLAMA_VISION_MODEL is required for Ollama visual analysis")
    if getattr(settings, "ollama_timeout_seconds", 0) <= 0:
        raise OllamaConfigurationError("OLLAMA_TIMEOUT_SECONDS must be positive")
    max_frames = getattr(settings, "ollama_max_frames", 8)
    if max_frames < 1 or max_frames > 100:
        raise OllamaConfigurationError("OLLAMA_MAX_FRAMES must be between 1 and 100")
    max_bytes = getattr(settings, "ollama_max_image_bytes", 4194304)
    if max_bytes < 1024 or max_bytes > 20 * 1024 * 1024:
        raise OllamaConfigurationError("OLLAMA_MAX_IMAGE_BYTES must be between 1 KiB and 20 MiB")
    max_dim = getattr(settings, "ollama_max_image_dimension", 1024)
    if max_dim < 64 or max_dim > 8000:
        raise OllamaConfigurationError("OLLAMA_MAX_IMAGE_DIMENSION must be between 64 and 8000")
    if getattr(settings, "ollama_min_frame_gap_seconds", 1.0) < 0:
        raise OllamaConfigurationError("OLLAMA_MIN_FRAME_GAP_SECONDS cannot be negative")
    dup = getattr(settings, "ollama_duplicate_threshold", 0.012)
    if not 0 <= dup <= 1:
        raise OllamaConfigurationError("OLLAMA_DUPLICATE_THRESHOLD must be between 0 and 1")


def _create_http_client(settings) -> httpx.Client:
    return httpx.Client(
        base_url=settings.ollama_base_url.rstrip("/"),
        timeout=httpx.Timeout(settings.ollama_timeout_seconds, connect=5.0),
    )


def _model_matches(target: str, installed_names: set[str]) -> bool:
    if target in installed_names:
        return True
    if ":" not in target and f"{target}:latest" in installed_names:
        return True
    return False


class OllamaVisionSession:
    """Reusable HTTP session for analyzing selected frames without reloading the model per frame."""

    def __init__(self, settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._owns_client = client is None
        self._client = client or _create_http_client(settings)
        self._verified = False

    def __enter__(self) -> "OllamaVisionSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def ensure_model_ready(self) -> None:
        if self._verified:
            return
        try:
            response = self._client.get("/api/tags")
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise OllamaUnavailableError(
                "Timed out connecting to local Ollama. Ensure Ollama is running and responsive."
            ) from exc
        except httpx.RequestError as exc:
            raise OllamaUnavailableError(
                "Local Ollama server is unavailable. Start Ollama and verify OLLAMA_BASE_URL."
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise OllamaUnavailableError(
                f"Local Ollama status check failed (HTTP {exc.response.status_code})."
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise OllamaUnavailableError("Local Ollama returned an invalid response from /api/tags.") from exc

        models = payload.get("models") or []
        installed = {
            str(name)
            for item in models
            if isinstance(item, dict)
            for name in (item.get("name"), item.get("model"))
            if name
        }
        target = self._settings.ollama_vision_model
        if not _model_matches(target, installed):
            raise OllamaUnavailableError(
                f"Ollama vision model '{target}' is not installed locally. Run 'ollama pull {target}' first."
            )
        self._verified = True

    def analyze_frame(self, frame_path: Path, *, timestamp_seconds: float) -> VisualObservation:
        """Prepare a real extracted JPEG frame and run local Ollama vision inference."""
        self.ensure_model_ready()
        image_bytes = prepare_frame_image(
            frame_path,
            max_dimension=self._settings.ollama_max_image_dimension,
            max_bytes=self._settings.ollama_max_image_bytes,
        )
        encoded_image = base64.b64encode(image_bytes).decode("ascii")
        request_body: dict[str, Any] = {
            "model": self._settings.ollama_vision_model,
            "stream": False,
            "keep_alive": self._settings.ollama_keep_alive,
            "format": VisualObservation.model_json_schema(),
            "options": {"temperature": 0.1},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a careful visual observer for cooking videos. Report only what is directly visible "
                        "in the frame, note cookware/utensils, colour, texture, and consistency cues, clearly state "
                        "uncertainty when ambiguous, and never invent quantities or unseen ingredients."
                    ),
                },
                {
                    "role": "user",
                    "content": OLLAMA_VISION_PROMPT.format(
                        timestamp=timestamp_seconds,
                        frame_name=frame_path.name,
                    ),
                    "images": [encoded_image],
                },
            ],
        }
        try:
            response = self._client.post("/api/chat", json=request_body)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise OllamaUnavailableError(
                f"Ollama vision request timed out for frame {frame_path.name} ({timestamp_seconds:.2f}s)."
            ) from exc
        except httpx.RequestError as exc:
            raise OllamaUnavailableError(
                "Lost connection to local Ollama during visual frame analysis."
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            detail = ""
            try:
                detail = str(exc.response.json().get("error") or "")
            except ValueError:
                detail = exc.response.text[:200]
            if status_code == 404:
                raise OllamaUnavailableError(
                    f"Ollama model '{self._settings.ollama_vision_model}' was not found locally."
                ) from exc
            raise VisualAnalysisError(
                f"Ollama visual analysis failed (HTTP {status_code}): {detail or 'model execution error'}"
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise VisualAnalysisError("Ollama returned malformed JSON response") from exc
        if body.get("error"):
            raise VisualAnalysisError(f"Ollama returned an error: {body['error']}")
        content = (body.get("message") or {}).get("content")
        if isinstance(content, dict):
            try:
                return VisualObservation.model_validate(content)
            except ValidationError as exc:
                raise VisualAnalysisError(
                    f"Ollama observation did not match the required schema: {exc.errors()[0]['msg']}"
                ) from exc
        if not content or not isinstance(content, str):
            raise VisualAnalysisError("Ollama returned no observation text for frame")
        return parse_observation(content)
