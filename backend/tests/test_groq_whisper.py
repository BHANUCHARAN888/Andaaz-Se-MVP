"""Offline tests for the optional Groq transcription provider."""
import io
import wave

import httpx
import pytest

from app.core.config import Settings
from app.services.groq_whisper_service import (
    GROQ_MODEL, MAX_AUDIO_BYTES, GroqTranscriptionError,
    parse_groq_transcript, transcribe_audio_with_groq,
)
from app.services.transcribe_service import (
    TranscriptionConfigurationError, validate_transcription_settings,
)


@pytest.fixture
def wav(tmp_path):
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 160)
    return path


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-only-placeholder")


def test_multilingual_request_and_segments(wav, key):
    def respond(request):
        assert request.method == "POST"
        assert request.url.path == "/openai/v1/audio/transcriptions"
        body = request.read()
        assert GROQ_MODEL.encode() in body
        assert b"verbose_json" in body and b"timestamp_granularities[]" in body
        assert b"audio/wav" in body and b"hi" in body
        return httpx.Response(200, json={
            "text": "\u0926\u0942\u0927 \u0921\u093e\u0932\u0947\u0902. Mix well.",
            "language": "hindi",
            "segments": [
                {"text": "\u0926\u0942\u0927 \u0921\u093e\u0932\u0947\u0902.", "start": 0.25, "end": 1.5},
                {"text": "Mix well.", "start": 2.0, "end": 3.0},
            ],
        })
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = transcribe_audio_with_groq(wav, "hi-IN", client=client)
    assert result["segments"][0]["start_seconds"] == 0.25
    assert result["segments"][1]["end_seconds"] == 3.0
    assert result["segments"][1]["text"] == "Mix well."
    assert result["detected_languages"][0]["language_code"] == "hi"
    assert all(s["confidence"] is None for s in result["segments"])


def test_text_without_segments_keeps_timestamps_null():
    result = parse_groq_transcript({"text": "Add rice."})
    assert result["segments"][0]["start_seconds"] is None
    assert result["segments"][0]["end_seconds"] is None


@pytest.mark.parametrize("payload", [
    {}, [], {"text": "  "}, {"text": "Rice", "segments": "bad"},
    {"text": "Rice", "segments": [{"text": "Rice", "start": -1, "end": 2}]},
    {"text": "Rice", "segments": [{"text": "Rice", "start": 3, "end": 2}]},
    {"text": "Rice", "segments": [{"text": "Rice", "start": float("nan")}]},
])
def test_invalid_or_empty_response(payload):
    with pytest.raises(GroqTranscriptionError):
        parse_groq_transcript(payload)


@pytest.mark.parametrize("status, message", [
    (401, "authentication"), (403, "authentication"), (429, "rate limit"),
    (413, "size or format"), (415, "size or format"), (500, "HTTP 500"),
])
def test_http_failures_are_not_transcripts(wav, key, status, message):
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, text="test-only-placeholder")
    )) as client:
        with pytest.raises(GroqTranscriptionError, match=message) as exc:
            transcribe_audio_with_groq(wav, client=client)
    assert "test-only-placeholder" not in str(exc.value)


def test_timeout(wav, key):
    def timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)
    with httpx.Client(transport=httpx.MockTransport(timeout)) as client:
        with pytest.raises(GroqTranscriptionError, match="timed out"):
            transcribe_audio_with_groq(wav, client=client)


def test_invalid_json(wav, key):
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"not-json")
    )) as client:
        with pytest.raises(GroqTranscriptionError, match="invalid JSON"):
            transcribe_audio_with_groq(wav, client=client)


def test_large_and_unsupported_audio_never_sent(tmp_path, key):
    oversized = tmp_path / "large.wav"
    with oversized.open("wb") as f:
        f.truncate(MAX_AUDIO_BYTES + 1)
    wrong = tmp_path / "audio.mp3"
    wrong.write_bytes(b"not wav")
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"not wav")
    def forbidden(request):
        raise AssertionError("No request should be sent")
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        for path in (oversized, wrong, corrupt):
            with pytest.raises(GroqTranscriptionError):
                transcribe_audio_with_groq(path, client=client)


def test_missing_key_and_provider_selection(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    settings = Settings(transcription_provider="groq_whisper")
    with pytest.raises(TranscriptionConfigurationError, match="GROQ_API_KEY"):
        validate_transcription_settings(settings)
    monkeypatch.setenv("GROQ_API_KEY", "test-only-placeholder")
    assert validate_transcription_settings(settings, "te-IN")["language"] == "te"
    assert Settings(transcription_provider="faster_whisper").resolved_transcription_provider() == "faster_whisper"


def test_worker_persists_automatic_provenance(tmp_path, key, monkeypatch):
    from tests.test_phase6_readiness import database
    from app.models import Job, Transcript
    from app.workers import transcription
    engine, factory, ids, _ = database(tmp_path)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"mocked audio boundary")
    try:
        with factory() as db:
            row = Transcript(job_id=ids["job"], status="queued")
            db.add(row)
            db.commit()
            transcript_id = row.id
        calls = []
        def fake(path, **kwargs):
            calls.append(path)
            return parse_groq_transcript({"text": "Add rice.", "language": "english",
                "segments": [{"text": "Add rice.", "start": 1, "end": 2}]})
        monkeypatch.setattr(transcription, "transcribe_audio_with_groq", fake)
        monkeypatch.setattr(transcription, "create_clients",
                            lambda *a, **kw: pytest.fail("AWS must not run"))
        transcription.run_transcription(transcript_id, factory, Settings(
            transcription_provider="groq_whisper", audio_dir=tmp_path))
        with factory() as db:
            row = db.get(Transcript, transcript_id)
            assert row.status == "completed" and row.source == "automatic"
            assert row.segments[0]["start_seconds"] == 1
            assert row.detected_languages[0]["provider"] == "groq-whisper"
        assert calls == [audio]
    finally:
        engine.dispose()


@pytest.mark.parametrize("provider,local_demo,expected", [
    (None, False, "aws_transcribe"),
    (None, True, "faster_whisper"),
    ("faster_whisper", False, "faster_whisper"),
    ("groq_whisper", True, "groq_whisper"),
    ("demo", False, "demo"),
])
def test_provider_selection_keeps_existing_defaults(provider, local_demo, expected):
    from app.services.transcribe_service import resolve_transcription_provider
    settings = Settings(transcription_provider=provider, local_demo_mode=local_demo)
    assert resolve_transcription_provider(settings) == expected


def test_audio_size_boundary(wav):
    import struct
    from app.services.groq_whisper_service import _validate_audio
    # Extend the PCM data sparsely, keeping the WAV header consistent.
    with wav.open("r+b") as f:
        f.seek(4)
        f.write(struct.pack("<I", MAX_AUDIO_BYTES - 8))
        f.seek(40)
        f.write(struct.pack("<I", MAX_AUDIO_BYTES - 44))
        f.truncate(MAX_AUDIO_BYTES)
    _validate_audio(wav)
    with wav.open("ab") as f:
        f.write(b"\x00")
    with pytest.raises(GroqTranscriptionError, match="25 MB"):
        _validate_audio(wav)


def test_auto_language_and_extra_response_fields(wav, key):
    def respond(request):
        body = request.read()
        assert b'name="language"' not in body
        return httpx.Response(200, json={
            "text": "Mix well.", "language": "telugu", "extra": {"unused": True},
            "segments": [{"text": "Mix well.", "start": 1.25, "end": 2.5, "id": 8}],
        })
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = transcribe_audio_with_groq(wav, client=client)
    assert result["segments"] == [{"text": "Mix well.", "start_seconds": 1.25,
        "end_seconds": 2.5, "confidence": None, "language_code": "te"}]


def test_out_of_range_timestamp_is_a_transcription_error():
    with pytest.raises(GroqTranscriptionError, match="timestamps"):
        parse_groq_transcript({"text": "Rice", "segments": [{"text": "Rice", "start": 10**1000}]})


def test_groq_failure_stops_pipeline_without_a_transcript(tmp_path, key, monkeypatch):
    from tests.test_phase6_readiness import database
    from app.models import Transcript, PipelineRun, RecipeGeneration
    from app.workers import pipeline, transcription
    engine, factory, ids, _ = database(tmp_path)
    (tmp_path / "audio.wav").write_bytes(b"mocked audio boundary")
    calls = []
    def fail(path, **kwargs):
        calls.append(path)
        raise GroqTranscriptionError("Groq rate limit reached; retry later")
    monkeypatch.setattr(transcription, "transcribe_audio_with_groq", fail)
    monkeypatch.setattr(transcription, "create_clients", lambda *a, **kw: pytest.fail("AWS must not run"))
    try:
        pipeline.run_pipeline(ids["run"], factory, Settings(
            transcription_provider="groq_whisper", audio_dir=tmp_path))
        with factory() as db:
            row = db.query(Transcript).filter_by(job_id=ids["job"]).one()
            run = db.get(PipelineRun, ids["run"])
            assert row.status == "failed" and row.text is None
            assert "rate limit" in row.error_details
            assert run.status == "failed" and run.failed_stage == "transcription"
            assert db.query(RecipeGeneration).filter_by(job_id=ids["job"]).count() == 0
        assert calls == [tmp_path / "audio.wav"]
    finally:
        engine.dispose()
