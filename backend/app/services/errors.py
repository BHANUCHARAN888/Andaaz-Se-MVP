"""Remove sensitive local paths and credentials from persisted public errors."""
import re

_SECRET_PATTERNS = (
    re.compile(r"(?i)(aws_secret_access_key|aws_session_token|aws_access_key_id|password|secret)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"),
)
_WINDOWS_PATH = re.compile(r"(?i)\b[A-Z]:\\[^\s\"'<>|]+")
_UNIX_PATH = re.compile(r"(?<!:)\/(?:[^\s/]+\/)*[^\s,;\"']+")

def public_error(value: str, limit: int = 1000) -> str:
    text = value or "Processing failed"
    text = _WINDOWS_PATH.sub("[local path]", text)
    text = _UNIX_PATH.sub("[local path]", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted credential]", text)
    return text[:limit]
