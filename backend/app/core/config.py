"""Environment-based application settings."""

from dataclasses import dataclass
import os
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATH = BACKEND_DIR / ".env"


def _dotenv_values(path: Path | None = None) -> dict[str, str]:
    target = path if path is not None else DEFAULT_ENV_PATH
    values: dict[str, str] = {}
    if not target.is_file():
        return values

    for raw_line in target.read_text(encoding="utf-8").splitlines():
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
    local_demo_mode: bool = False
    transcription_provider: str | None = None
    visual_analysis_provider: str | None = None
    recipe_generation_provider: str | None = None
    whisper_model_size: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "auto"
    whisper_cpu_threads: int = 0
    whisper_beam_size: int = 5
    whisper_multilingual: bool = True
    whisper_local_files_only: bool = False
    whisper_download_root: str | None = None
    api_prefix: str = "/api"
    database_url: str = "sqlite:///./andaaz_se.db"
    durable_worker_count: int = 2
    db_pool_size: int = 5
    db_max_overflow: int = 2
    db_pool_timeout_seconds: float = 30.0
    max_upload_bytes: int = 524288000
    storage_provider: str = "local"
    derived_storage_provider: str = "local"
    upload_dir: Path = Path("storage/uploads")
    audio_dir: Path = Path("storage/audio")
    frames_dir: Path = Path("storage/frames")
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    aws_region: str | None = None
    aws_s3_bucket: str | None = None
    aws_transcribe_language_mode: str = "identify_multiple"
    aws_transcribe_language_options: tuple[str, ...] = ("en-IN", "hi-IN", "te-IN")
    aws_transcribe_language_code: str | None = None
    transcribe_poll_interval_seconds: float = 5.0
    transcribe_timeout_seconds: int = 10800
    aws_bedrock_model_id: str = "apac.amazon.nova-lite-v1:0"
    aws_bedrock_max_frames: int = 12
    aws_bedrock_max_image_bytes: int = 4194304
    aws_bedrock_max_image_dimension: int = 1280
    aws_bedrock_min_frame_gap_seconds: float = 1.0
    aws_bedrock_duplicate_threshold: float = 0.012
    aws_recipe_model_id: str = "apac.amazon.nova-lite-v1:0"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_vision_model: str = "qwen3-vl:2b"
    ollama_timeout_seconds: float = 120.0
    ollama_keep_alive: str = "10m"
    ollama_max_frames: int = 8
    ollama_max_image_bytes: int = 4194304
    ollama_max_image_dimension: int = 1024
    ollama_min_frame_gap_seconds: float = 1.0
    ollama_duplicate_threshold: float = 0.012
    frame_interval_seconds: float = 5.0
    max_sampled_frames: int = 120
    cors_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )

    @classmethod
    def from_environment(cls, env_file: Path | None = None) -> "Settings":
        defaults = cls()
        values = _dotenv_values(env_file)
        values.update(os.environ)
        return cls(
            app_name=values.get("APP_NAME", defaults.app_name),
            environment=values.get("ENVIRONMENT", defaults.environment),
            local_demo_mode=values.get("LOCAL_DEMO_MODE", "false").strip().lower() == "true",
            transcription_provider=(values.get("TRANSCRIPTION_PROVIDER") or "").strip().lower() or None,
            visual_analysis_provider=(values.get("VISUAL_ANALYSIS_PROVIDER") or "").strip().lower() or None,
            recipe_generation_provider=(values.get("RECIPE_GENERATION_PROVIDER") or "").strip().lower() or None,
            whisper_model_size=values.get("WHISPER_MODEL_SIZE", defaults.whisper_model_size).strip() or defaults.whisper_model_size,
            whisper_device=values.get("WHISPER_DEVICE", defaults.whisper_device).strip().lower() or defaults.whisper_device,
            whisper_compute_type=values.get("WHISPER_COMPUTE_TYPE", defaults.whisper_compute_type).strip().lower() or defaults.whisper_compute_type,
            whisper_cpu_threads=int(values.get("WHISPER_CPU_THREADS", defaults.whisper_cpu_threads)),
            whisper_beam_size=int(values.get("WHISPER_BEAM_SIZE", defaults.whisper_beam_size)),
            whisper_multilingual=values.get("WHISPER_MULTILINGUAL", str(defaults.whisper_multilingual)).strip().lower() == "true",
            whisper_local_files_only=values.get("WHISPER_LOCAL_FILES_ONLY", str(defaults.whisper_local_files_only)).strip().lower() == "true",
            whisper_download_root=values.get("WHISPER_DOWNLOAD_ROOT") or None,
            api_prefix=values.get("API_PREFIX", defaults.api_prefix).rstrip("/"),
            database_url=values.get("DATABASE_URL", defaults.database_url),
            durable_worker_count=int(values.get("DURABLE_WORKER_COUNT", defaults.durable_worker_count)),
            db_pool_size=int(values.get("DB_POOL_SIZE", defaults.db_pool_size)),
            db_max_overflow=int(values.get("DB_MAX_OVERFLOW", defaults.db_max_overflow)),
            db_pool_timeout_seconds=float(values.get("DB_POOL_TIMEOUT_SECONDS", defaults.db_pool_timeout_seconds)),
            max_upload_bytes=int(values.get("MAX_UPLOAD_BYTES", defaults.max_upload_bytes)),
            storage_provider=values.get("STORAGE_PROVIDER", defaults.storage_provider).strip().lower() or "local",
            derived_storage_provider=values.get("DERIVED_STORAGE_PROVIDER", defaults.derived_storage_provider).strip().lower() or "local",
            upload_dir=Path(values.get("UPLOAD_DIR", defaults.upload_dir)),
            audio_dir=Path(values.get("AUDIO_DIR", defaults.audio_dir)),
            frames_dir=Path(values.get("FRAMES_DIR", defaults.frames_dir)),
            ffmpeg_path=values.get("FFMPEG_PATH", defaults.ffmpeg_path),
            ffprobe_path=values.get("FFPROBE_PATH", defaults.ffprobe_path),
            aws_region=values.get("AWS_REGION") or None,
            aws_s3_bucket=values.get("AWS_S3_BUCKET") or None,
            aws_transcribe_language_mode=values.get("AWS_TRANSCRIBE_LANGUAGE_MODE", defaults.aws_transcribe_language_mode).strip().lower(),
            aws_transcribe_language_options=_csv_values(values.get("AWS_TRANSCRIBE_LANGUAGE_OPTIONS", ",".join(defaults.aws_transcribe_language_options))),
            aws_transcribe_language_code=values.get("AWS_TRANSCRIBE_LANGUAGE_CODE") or None,
            transcribe_poll_interval_seconds=float(values.get("AWS_TRANSCRIBE_POLL_INTERVAL_SECONDS", defaults.transcribe_poll_interval_seconds)),
            transcribe_timeout_seconds=int(values.get("AWS_TRANSCRIBE_TIMEOUT_SECONDS", defaults.transcribe_timeout_seconds)),
            aws_bedrock_model_id=values.get("AWS_BEDROCK_MODEL_ID", defaults.aws_bedrock_model_id).strip(),
            aws_bedrock_max_frames=int(values.get("AWS_BEDROCK_MAX_FRAMES", defaults.aws_bedrock_max_frames)),
            aws_bedrock_max_image_bytes=int(values.get("AWS_BEDROCK_MAX_IMAGE_BYTES", defaults.aws_bedrock_max_image_bytes)),
            aws_bedrock_max_image_dimension=int(values.get("AWS_BEDROCK_MAX_IMAGE_DIMENSION", defaults.aws_bedrock_max_image_dimension)),
            aws_bedrock_min_frame_gap_seconds=float(values.get("AWS_BEDROCK_MIN_FRAME_GAP_SECONDS", defaults.aws_bedrock_min_frame_gap_seconds)),
            aws_bedrock_duplicate_threshold=float(values.get("AWS_BEDROCK_DUPLICATE_THRESHOLD", defaults.aws_bedrock_duplicate_threshold)),
            aws_recipe_model_id=values.get("AWS_RECIPE_MODEL_ID", values.get("AWS_BEDROCK_MODEL_ID", defaults.aws_recipe_model_id)).strip(),
            ollama_base_url=values.get("OLLAMA_BASE_URL", defaults.ollama_base_url).strip().rstrip("/"),
            ollama_vision_model=values.get("OLLAMA_VISION_MODEL", defaults.ollama_vision_model).strip(),
            ollama_timeout_seconds=float(values.get("OLLAMA_TIMEOUT_SECONDS", defaults.ollama_timeout_seconds)),
            ollama_keep_alive=values.get("OLLAMA_KEEP_ALIVE", defaults.ollama_keep_alive).strip() or defaults.ollama_keep_alive,
            ollama_max_frames=int(values.get("OLLAMA_MAX_FRAMES", defaults.ollama_max_frames)),
            ollama_max_image_bytes=int(values.get("OLLAMA_MAX_IMAGE_BYTES", defaults.ollama_max_image_bytes)),
            ollama_max_image_dimension=int(values.get("OLLAMA_MAX_IMAGE_DIMENSION", defaults.ollama_max_image_dimension)),
            ollama_min_frame_gap_seconds=float(values.get("OLLAMA_MIN_FRAME_GAP_SECONDS", defaults.ollama_min_frame_gap_seconds)),
            ollama_duplicate_threshold=float(values.get("OLLAMA_DUPLICATE_THRESHOLD", defaults.ollama_duplicate_threshold)),
            frame_interval_seconds=float(values.get("FRAME_INTERVAL_SECONDS", defaults.frame_interval_seconds)),
            max_sampled_frames=int(values.get("MAX_SAMPLED_FRAMES", defaults.max_sampled_frames)),
            cors_origins=_csv_values(
                values.get("CORS_ORIGINS", ",".join(defaults.cors_origins))
            ),
        )

    def resolved_transcription_provider(self) -> str:
        if self.transcription_provider:
            return self.transcription_provider
        return "faster_whisper" if self.local_demo_mode else "aws_transcribe"

    def resolved_visual_analysis_provider(self) -> str:
        if self.visual_analysis_provider:
            return self.visual_analysis_provider
        return "ollama" if self.local_demo_mode else "aws_bedrock"

    def resolved_recipe_generation_provider(self) -> str:
        if self.recipe_generation_provider:
            return self.recipe_generation_provider
        return "demo" if self.local_demo_mode else "aws_strands"
