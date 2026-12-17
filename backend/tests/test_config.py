"""Environment configuration loading tests."""

from pathlib import Path

from app.core.config import Settings


def test_settings_read_dotenv_and_prefer_process_environment(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / ".env").write_text(
        "APP_NAME=Local Andaaz API\nCORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_NAME", "Environment override")

    settings = Settings.from_environment()

    assert settings.app_name == "Environment override"
    assert settings.cors_origins == (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
