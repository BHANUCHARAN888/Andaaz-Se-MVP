"""Environment-based application settings."""

from dataclasses import dataclass
import os
from pathlib import Path


def _dotenv_values(path: Path = Path(".env")) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", maxsplit=1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _csv_values(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    app_name: str = "Andaaz Se API"
    environment: str = "development"
    api_prefix: str = "/api"
    database_url: str = "sqlite:///./andaaz_se.db"
    max_upload_bytes: int = 524288000
    upload_dir: Path = Path("storage/uploads")
    audio_dir: Path = Path("storage/audio")
    frames_dir: Path = Path("storage/frames")
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    frame_interval_seconds: float = 5.0
    max_sampled_frames: int = 120
    cors_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )

    @classmethod
    def from_environment(cls) -> "Settings":
        defaults = cls()
        values = _dotenv_values()
        values.update(os.environ)
        return cls(
            app_name=values.get("APP_NAME", defaults.app_name),
            environment=values.get("ENVIRONMENT", defaults.environment),
            api_prefix=values.get("API_PREFIX", defaults.api_prefix).rstrip("/"),
            database_url=values.get("DATABASE_URL", defaults.database_url),
            max_upload_bytes=int(values.get("MAX_UPLOAD_BYTES", defaults.max_upload_bytes)),
            upload_dir=Path(values.get("UPLOAD_DIR", defaults.upload_dir)),
            audio_dir=Path(values.get("AUDIO_DIR", defaults.audio_dir)),
            frames_dir=Path(values.get("FRAMES_DIR", defaults.frames_dir)),
            ffmpeg_path=values.get("FFMPEG_PATH", defaults.ffmpeg_path),
            ffprobe_path=values.get("FFPROBE_PATH", defaults.ffprobe_path),
            frame_interval_seconds=float(values.get("FRAME_INTERVAL_SECONDS", defaults.frame_interval_seconds)),
            max_sampled_frames=int(values.get("MAX_SAMPLED_FRAMES", defaults.max_sampled_frames)),
            cors_origins=_csv_values(
                values.get("CORS_ORIGINS", ",".join(defaults.cors_origins))
            ),
        )
