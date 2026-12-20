"""Transcription provider routing, Amazon Transcribe batch helpers, and parsing."""
from typing import Any

from app.services.whisper_service import WhisperConfigurationError, validate_whisper_settings

SUPPORTED_BATCH_LANGUAGES = {"en-IN", "en-US", "hi-IN", "te-IN"}
LANGUAGE_MODES = {"explicit", "identify", "identify_multiple"}
TRANSCRIPTION_PROVIDERS = {"faster_whisper", "groq_whisper", "aws_transcribe", "demo"}

class TranscriptionConfigurationError(ValueError):
    pass


def resolve_transcription_provider(settings) -> str:
    if hasattr(settings, "resolved_transcription_provider"):
        provider = settings.resolved_transcription_provider()
    elif getattr(settings, "transcription_provider", None):
        provider = str(settings.transcription_provider).strip().lower()
    else:
        provider = "faster_whisper" if getattr(settings, "local_demo_mode", False) else "aws_transcribe"
    if provider not in TRANSCRIPTION_PROVIDERS:
        raise TranscriptionConfigurationError(
            f"TRANSCRIPTION_PROVIDER must be one of {', '.join(sorted(TRANSCRIPTION_PROVIDERS))}"
        )
    return provider

def build_language_parameters(mode: str, options: tuple[str, ...], configured_code: str | None, override_code: str | None = None) -> dict[str, Any]:
    explicit_code = override_code or configured_code
    if override_code and override_code not in SUPPORTED_BATCH_LANGUAGES:
        raise TranscriptionConfigurationError(f"Unsupported Transcribe language code: {override_code}")
    if mode not in LANGUAGE_MODES:
        raise TranscriptionConfigurationError("AWS_TRANSCRIBE_LANGUAGE_MODE must be explicit, identify, or identify_multiple")
    invalid = sorted(set(options) - SUPPORTED_BATCH_LANGUAGES)
    if mode == "explicit" and explicit_code and explicit_code not in SUPPORTED_BATCH_LANGUAGES:
        raise TranscriptionConfigurationError(f"Unsupported Transcribe language code: {explicit_code}")
    if invalid:
        raise TranscriptionConfigurationError(f"Unsupported language option(s): {', '.join(invalid)}")
    if override_code:
        return {"LanguageCode": override_code}
    if mode == "explicit":
        if not explicit_code:
            raise TranscriptionConfigurationError("Explicit language mode requires AWS_TRANSCRIBE_LANGUAGE_CODE or a request language_code")
        return {"LanguageCode": explicit_code}
    if not options:
        raise TranscriptionConfigurationError("AWS_TRANSCRIBE_LANGUAGE_OPTIONS must include at least one supported language")
    if mode == "identify":
        return {"IdentifyLanguage": True, "LanguageOptions": list(options)}
    if len(options) < 2:
        raise TranscriptionConfigurationError("identify_multiple requires at least two LanguageOptions")
    return {"IdentifyMultipleLanguages": True, "LanguageOptions": list(options)}

def validate_transcription_settings(settings, override_code: str | None = None) -> dict[str, Any]:
    provider = resolve_transcription_provider(settings)
    if provider == "groq_whisper":
        from app.services.groq_whisper_service import GroqTranscriptionError, validate_groq_settings
        try:
            return validate_groq_settings(override_code)
        except GroqTranscriptionError as exc:
            raise TranscriptionConfigurationError(str(exc)) from None
    if provider == "faster_whisper":
        try:
            return validate_whisper_settings(settings, override_code)
        except WhisperConfigurationError as exc:
            raise TranscriptionConfigurationError(str(exc)) from exc
    if provider == "demo":
        if override_code and override_code not in SUPPORTED_BATCH_LANGUAGES:
            raise TranscriptionConfigurationError(f"Unsupported Transcribe language code: {override_code}")
        return {"LanguageCode": override_code} if override_code else {"DemoMode": True}
    if not settings.aws_region:
        raise TranscriptionConfigurationError("AWS_REGION is required to start transcription")
    if not settings.aws_s3_bucket:
        raise TranscriptionConfigurationError("AWS_S3_BUCKET is required to start transcription")
    params = build_language_parameters(settings.aws_transcribe_language_mode, settings.aws_transcribe_language_options, settings.aws_transcribe_language_code, override_code)
    if settings.transcribe_poll_interval_seconds <= 0 or settings.transcribe_timeout_seconds <= 0:
        raise TranscriptionConfigurationError("Transcription polling interval and timeout must be positive")
    return params

def start_batch_job(client, *, job_name: str, media_uri: str, bucket: str, output_key: str, language_parameters: dict[str, Any]) -> dict[str, Any]:
    return client.start_transcription_job(
        TranscriptionJobName=job_name,
        Media={"MediaFileUri": media_uri},
        MediaFormat="wav",
        OutputBucketName=bucket,
        OutputKey=output_key,
        **language_parameters,
    )

def parse_transcript(payload: dict[str, Any], job_detail: dict[str, Any] | None = None) -> dict[str, Any]:
    results = payload.get("results", {})
    transcripts = results.get("transcripts", [])
    text = transcripts[0].get("transcript", "") if transcripts else ""
    segments: list[dict[str, Any]] = []
    previous_spoken: dict[str, Any] | None = None
    for item in results.get("items", []):
        alternatives = item.get("alternatives", [])
        content = alternatives[0].get("content", "") if alternatives else ""
        if item.get("type") == "punctuation":
            if previous_spoken is not None:
                previous_spoken["text"] += content
            continue
        if not content:
            continue
        alternative = alternatives[0] if alternatives else {}
        try:
            confidence = float(alternative["confidence"]) if alternative.get("confidence") is not None else None
        except (TypeError, ValueError):
            confidence = None
        segment = {
            "text": content,
            "start_seconds": float(item["start_time"]) if item.get("start_time") is not None else None,
            "end_seconds": float(item["end_time"]) if item.get("end_time") is not None else None,
            "confidence": confidence,
            "language_code": item.get("language_code"),
        }
        segments.append(segment)
        previous_spoken = segment
    detail = job_detail or {}
    detected = results.get("language_codes") or []
    if not detected:
        code = results.get("language_code") or detail.get("LanguageCode")
        if code:
            detected = [{"language_code": code, "confidence": detail.get("IdentifiedLanguageScore")}]
    return {"text": text, "segments": segments, "detected_languages": detected}
