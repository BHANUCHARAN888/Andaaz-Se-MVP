"""S3 audio storage helpers for Amazon Transcribe batch input."""
from pathlib import Path

class StorageServiceError(RuntimeError):
    pass

def upload_audio(s3_client, audio_path: Path, bucket: str, key: str) -> str:
    if not audio_path.is_file():
        raise StorageServiceError("Extracted audio file is missing")
    try:
        s3_client.upload_file(str(audio_path), bucket, key, ExtraArgs={"ContentType": "audio/wav"})
    except Exception as exc:
        raise StorageServiceError(f"Could not upload audio to S3: {exc}") from exc
    return f"s3://{bucket}/{key}"
