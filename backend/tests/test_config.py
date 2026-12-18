"""Environment configuration loading tests."""

from pathlib import Path

from app.core import config
from app.core.config import Settings


def test_settings_read_dotenv_and_prefer_process_environment(
    tmp_path: Path, monkeypatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_NAME=Local Andaaz API\nCORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APP_NAME", "Environment override")

    settings = Settings.from_environment(env_file=env_file)

    assert settings.app_name == "Environment override"
    assert settings.cors_origins == (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )


def test_settings_load_backend_dotenv_regardless_of_working_directory(
    tmp_path: Path, monkeypatch
) -> None:
    backend_dir = config.BACKEND_DIR
    project_root = backend_dir.parent
    assert config.DEFAULT_ENV_PATH == backend_dir / ".env"

    for key in ("APP_NAME", "LOCAL_DEMO_MODE", "API_PREFIX", "AWS_REGION"):
        monkeypatch.delenv(key, raising=False)

    # Decoy .env in another directory must not override canonical backend/.env.
    (tmp_path / ".env").write_text("APP_NAME=Wrong CWD File\n", encoding="utf-8")

    monkeypatch.chdir(backend_dir)
    from_backend = Settings.from_environment()

    monkeypatch.chdir(project_root)
    from_root = Settings.from_environment()

    monkeypatch.chdir(tmp_path)
    from_other = Settings.from_environment()

    assert from_backend.app_name == from_root.app_name == from_other.app_name
    assert from_backend.local_demo_mode == from_root.local_demo_mode == from_other.local_demo_mode
    assert from_backend.api_prefix == from_root.api_prefix == from_other.api_prefix
    assert from_backend.aws_region == from_root.aws_region == from_other.aws_region
    assert from_other.app_name != "Wrong CWD File"


def test_settings_missing_dotenv_is_handled_safely(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("LOCAL_DEMO_MODE", raising=False)
    monkeypatch.setenv("APP_NAME", "Env Fallback")

    settings = Settings.from_environment(env_file=tmp_path / "missing.env")

    assert settings.app_name == "Env Fallback"
    assert settings.local_demo_mode is False
    assert settings.api_prefix == "/api"
