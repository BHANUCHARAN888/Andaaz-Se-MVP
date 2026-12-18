"""Local multilingual speech transcription using Faster-Whisper."""

from __future__ import annotations

import logging
import math
from pathlib import Path
import threading
from typing import Any

logger = logging.getLogger(__name__)

WHISPER_PROVIDER_NAME = "faster-whisper"
VALID_WHISPER_DEVICES = {"auto", "cpu", "cuda"}
VALID_WHISPER_COMPUTE_TYPES = {
    "auto",
    "default",
    "int8",
    "int8_float16",
    "int8_float32",
    "float16",
    "float32",
}

_MODEL_CACHE: dict[tuple[Any, ...], Any] = {}
_MODEL_LOCK = threading.Lock()


class WhisperConfigurationError(ValueError):
    pass


class WhisperTranscriptionError(RuntimeError):
    pass


def clear_whisper_model_cache() -> None:
    """Clear cached WhisperModel instances (primarily for tests)."""
    with _MODEL_LOCK:
        _MODEL_CACHE.clear()


def _cuda_available() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def resolve_whisper_runtime(device: str, compute_type: str) -> tuple[str, str]:
    """Resolve CPU-friendly defaults with optional CUDA support."""
    normalized_device = (device or "auto").strip().lower()
    normalized_compute = (compute_type or "auto").strip().lower()
    if normalized_device not in VALID_WHISPER_DEVICES:
        raise WhisperConfigurationError(
            f"WHISPER_DEVICE must be one of {', '.join(sorted(VALID_WHISPER_DEVICES))}"
        )
    if normalized_compute not in VALID_WHISPER_COMPUTE_TYPES:
        raise WhisperConfigurationError(
            f"WHISPER_COMPUTE_TYPE must be one of {', '.join(sorted(VALID_WHISPER_COMPUTE_TYPES))}"
        )
    resolved_device = ("cuda" if _cuda_available() else "cpu") if normalized_device == "auto" else normalized_device
    if normalized_compute == "auto":
        resolved_compute = "float16" if resolved_device == "cuda" else "int8"
    else:
        resolved_compute = normalized_compute
    return resolved_device, resolved_compute


def normalize_whisper_language(language_code: str | None) -> str | None:
    """Map optional BCP-47 tags like hi-IN to Whisper ISO language codes."""
    if not language_code or not language_code.strip():
        return None
    base = language_code.strip().replace("_", "-").split("-", maxsplit=1)[0].lower()
    from faster_whisper.tokenizer import _LANGUAGE_CODES

    if base not in _LANGUAGE_CODES:
        raise WhisperConfigurationError(f"Unsupported Whisper language code: {language_code}")
    return base


def validate_whisper_settings(settings, override_code: str | None = None) -> dict[str, Any]:
    """Validate Whisper configuration and optional language code without loading weights."""
    if not (getattr(settings, "whisper_model_size", "") or "").strip():
        raise WhisperConfigurationError("WHISPER_MODEL_SIZE must not be empty")
    if getattr(settings, "whisper_cpu_threads", 0) < 0:
        raise WhisperConfigurationError("WHISPER_CPU_THREADS cannot be negative")
    if getattr(settings, "whisper_beam_size", 5) < 1:
        raise WhisperConfigurationError("WHISPER_BEAM_SIZE must be at least 1")
    device, compute_type = resolve_whisper_runtime(
        getattr(settings, "whisper_device", "auto"),
        getattr(settings, "whisper_compute_type", "auto"),
    )
    language = normalize_whisper_language(override_code)
    return {
        "provider": WHISPER_PROVIDER_NAME,
        "model": settings.whisper_model_size,
        "device": device,
        "compute_type": compute_type,
        "language": language,
    }


def _create_whisper_model(model_size: str, **kwargs: Any) -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(model_size, **kwargs)


def get_whisper_model(settings) -> tuple[Any, str, str]:
    """Return a cached WhisperModel instance for the configured model and runtime."""
    device, compute_type = resolve_whisper_runtime(settings.whisper_device, settings.whisper_compute_type)
    cache_key = (
        settings.whisper_model_size,
        device,
        compute_type,
        settings.whisper_cpu_threads,
        settings.whisper_download_root,
        settings.whisper_local_files_only,
    )
    with _MODEL_LOCK:
        model = _MODEL_CACHE.get(cache_key)
        if model is None:
            kwargs: dict[str, Any] = {
                "device": device,
                "compute_type": compute_type,
                "cpu_threads": settings.whisper_cpu_threads,
                "local_files_only": settings.whisper_local_files_only,
            }
            if settings.whisper_download_root:
                kwargs["download_root"] = settings.whisper_download_root
            logger.info(
                "Loading Faster-Whisper model '%s' (device=%s, compute_type=%s)",
                settings.whisper_model_size,
                device,
                compute_type,
            )
            model = _create_whisper_model(settings.whisper_model_size, **kwargs)
            _MODEL_CACHE[cache_key] = model
        return model, device, compute_type


def _segment_confidence(segment: Any) -> float | None:
    """Compute segment confidence only when genuine probability data is present."""
    words = getattr(segment, "words", None)
    if words:
        probs = [float(word.probability) for word in words if getattr(word, "probability", None) is not None]
        if probs:
            return round(max(0.0, min(1.0, sum(probs) / len(probs))), 4)
    avg_logprob = getattr(segment, "avg_logprob", None)
    if isinstance(avg_logprob, (int, float)) and math.isfinite(avg_logprob) and avg_logprob <= 0:
        return round(max(0.0, min(1.0, math.exp(float(avg_logprob)))), 4)
    return None


def transcribe_audio_with_whisper(
    audio_path: Path,
    settings,
    requested_language_code: str | None = None,
) -> dict[str, Any]:
    """Transcribe a local WAV file with Faster-Whisper without sending audio externally."""
    if not audio_path.is_file():
        raise WhisperTranscriptionError("Extracted audio file is missing")
    language = normalize_whisper_language(requested_language_code)
    model, device, compute_type = get_whisper_model(settings)
    multilingual = bool(getattr(settings, "whisper_multilingual", True)) and language is None
    logger.info(
        "Transcribing local audio %s with Faster-Whisper (model=%s, language=%s, multilingual=%s)",
        audio_path.name,
        settings.whisper_model_size,
        language or "auto",
        multilingual,
    )
    segments_iter, info = model.transcribe(
        str(audio_path),
        language=language,
        beam_size=getattr(settings, "whisper_beam_size", 5),
        multilingual=multilingual,
    )

    segments: list[dict[str, Any]] = []
    detected_language = getattr(info, "language", None) or language
    for segment in segments_iter:
        text = str(getattr(segment, "text", "") or "").strip()
        if not text:
            continue
        start_seconds = round(max(0.0, float(segment.start)), 3)
        end_seconds = round(max(start_seconds, float(segment.end)), 3)
        seg_language = getattr(segment, "language", None) or detected_language
        segments.append(
            {
                "text": text,
                "start_seconds": start_seconds,
                "end_seconds": end_seconds,
                "confidence": _segment_confidence(segment),
                "language_code": seg_language,
            }
        )

    raw_prob = getattr(info, "language_probability", None)
    language_confidence = (
        round(max(0.0, min(1.0, float(raw_prob))), 4)
        if isinstance(raw_prob, (int, float)) and math.isfinite(raw_prob)
        else None
    )
    full_text = " ".join(item["text"] for item in segments)
    return {
        "text": full_text,
        "segments": segments,
        "detected_languages": [
            {
                "language_code": detected_language,
                "confidence": language_confidence,
                "provider": WHISPER_PROVIDER_NAME,
                "model": settings.whisper_model_size,
                "device": device,
                "compute_type": compute_type,
                "transcription_type": "real",
                "is_demo": False,
            }
        ],
    }
