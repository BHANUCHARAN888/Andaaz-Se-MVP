"""Optional Groq speech-to-text adapter for extracted PCM WAV files."""
from contextlib import nullcontext
import math
import os
from pathlib import Path
import re
import wave

import httpx

GROQ_MODEL = "whisper-large-v3"
GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
# Conservative limit for Groq's documented free-tier upload size.
MAX_AUDIO_BYTES = 25_000_000


class GroqTranscriptionError(ValueError):
    """A safe, user-facing transcription failure."""


def validate_groq_settings(language_code: str | None = None) -> dict:
    if not os.environ.get("GROQ_API_KEY", "").strip():
        raise GroqTranscriptionError("GROQ_API_KEY is required for Groq transcription")
    language = None
    if language_code and language_code.strip():
        language = language_code.strip().replace("_", "-").split("-", 1)[0].lower()
        if not re.fullmatch(r"[a-z]{2}", language):
            raise GroqTranscriptionError("Groq language must be a two-letter language code")
    return {"provider": "groq_whisper", "model": GROQ_MODEL, "language": language}


def _validate_audio(path: Path) -> None:
    if not path.is_file():
        raise GroqTranscriptionError("Extracted audio file is missing")
    if path.suffix.lower() != ".wav":
        raise GroqTranscriptionError("Groq transcription expects an extracted WAV file")
    size = path.stat().st_size
    if size == 0 or size > MAX_AUDIO_BYTES:
        raise GroqTranscriptionError("Audio must be nonempty and no larger than 25 MB")
    try:
        with wave.open(str(path), "rb") as audio:
            if audio.getnframes() <= 0 or audio.getsampwidth() != 2:
                raise GroqTranscriptionError("Audio must contain 16-bit PCM samples")
    except (wave.Error, EOFError) as exc:
        raise GroqTranscriptionError("Audio must be a valid PCM WAV file") from None


_LANGUAGE_NAMES = {
    "english": "en", "hindi": "hi", "telugu": "te", "tamil": "ta",
    "kannada": "kn", "malayalam": "ml", "marathi": "mr", "bengali": "bn",
    "spanish": "es", "french": "fr", "german": "de", "urdu": "ur",
}


def _language_code(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return _LANGUAGE_NAMES.get(value) or (value if re.fullmatch(r"[a-z]{2}", value) else None)


def _time(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GroqTranscriptionError("Groq returned invalid segment timestamps")
    try:
        value = float(value)
    except OverflowError:
        raise GroqTranscriptionError("Groq returned invalid segment timestamps") from None
    if not math.isfinite(value) or value < 0:
        raise GroqTranscriptionError("Groq returned invalid segment timestamps")
    return value


def parse_groq_transcript(payload: object) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        raise GroqTranscriptionError("Groq returned an invalid transcription response")
    text = payload["text"].strip()
    if not text:
        raise GroqTranscriptionError("Groq returned an empty transcript")
    language = _language_code(payload.get("language"))
    raw_segments = payload.get("segments")
    if raw_segments is not None and not isinstance(raw_segments, list):
        raise GroqTranscriptionError("Groq returned invalid transcript segments")
    segments = []
    for segment in raw_segments or []:
        if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
            raise GroqTranscriptionError("Groq returned invalid transcript segments")
        content = segment["text"].strip()
        if not content:
            continue
        start, end = _time(segment.get("start")), _time(segment.get("end"))
        if start is not None and end is not None and end < start:
            raise GroqTranscriptionError("Groq returned invalid segment timestamps")
        segments.append({"text": content, "start_seconds": start, "end_seconds": end,
                         "confidence": None, "language_code": language})
    if not segments:
        segments = [{"text": text, "start_seconds": None, "end_seconds": None,
                     "confidence": None, "language_code": language}]
    detected = [{"language_code": language, "confidence": None, "provider": "groq-whisper"}] if language else [
        {"provider": "groq-whisper"}]
    return {"text": text, "segments": segments, "detected_languages": detected}


def transcribe_audio_with_groq(path: Path, requested_language_code: str | None = None, *,
                               client: httpx.Client | None = None) -> dict:
    config = validate_groq_settings(requested_language_code)
    _validate_audio(path)
    data = {"model": GROQ_MODEL, "response_format": "verbose_json",
            "timestamp_granularities[]": "segment"}
    if config["language"]:
        data["language"] = config["language"]
    try:
        with (nullcontext(client) if client is not None else
              httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0))) as http:
            with path.open("rb") as audio:
                response = http.post(
                    GROQ_TRANSCRIPTION_URL,
                    headers={"Authorization": "Bearer " + os.environ["GROQ_API_KEY"].strip()},
                    data=data, files={"file": (path.name, audio, "audio/wav")},
                )
    except httpx.TimeoutException:
        raise GroqTranscriptionError("Groq transcription timed out") from None
    except (httpx.RequestError, OSError):
        raise GroqTranscriptionError("Could not reach Groq transcription service") from None
    if response.status_code in (401, 403):
        raise GroqTranscriptionError("Groq authentication failed")
    if response.status_code == 429:
        raise GroqTranscriptionError("Groq rate limit reached; retry later")
    if response.status_code in (413, 415, 422):
        raise GroqTranscriptionError("Groq rejected the audio size or format")
    if not response.is_success:
        raise GroqTranscriptionError(f"Groq transcription failed (HTTP {response.status_code})")
    try:
        payload = response.json()
    except ValueError:
        raise GroqTranscriptionError("Groq returned invalid JSON") from None
    return parse_groq_transcript(payload)
