"""Health and root endpoint tests."""

from pathlib import Path

from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app
from tests.conftest import request_app


def test_health(test_app: FastAPI) -> None:
    response = request_app(test_app, "GET", "/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_root(test_app: FastAPI) -> None:
    response = request_app(test_app, "GET", "/api/")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_cors_allows_vite_origin(test_app: FastAPI) -> None:
    response = request_app(
        test_app,
        "OPTIONS",
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_capabilities_reports_active_ai_providers(tmp_path: Path) -> None:
    cases = [
        (
            Settings(
                database_url=f"sqlite:///{tmp_path / 'aws.db'}",
                local_demo_mode=False,
            ),
            False,
            {
                "transcription": "aws_transcribe",
                "visual_analysis": "aws_bedrock",
                "recipe_generation": "aws_strands",
            },
        ),
        (
            Settings(
                database_url=f"sqlite:///{tmp_path / 'local_demo.db'}",
                local_demo_mode=True,
                transcription_provider="faster_whisper",
                visual_analysis_provider="ollama",
                recipe_generation_provider="demo",
            ),
            True,
            {
                "transcription": "faster_whisper",
                "visual_analysis": "ollama",
                "recipe_generation": "demo",
            },
        ),
        (
            Settings(
                database_url=f"sqlite:///{tmp_path / 'mixed.db'}",
                local_demo_mode=True,
                transcription_provider="faster_whisper",
                visual_analysis_provider="aws_bedrock",
                recipe_generation_provider="aws_strands",
            ),
            True,
            {
                "transcription": "faster_whisper",
                "visual_analysis": "aws_bedrock",
                "recipe_generation": "aws_strands",
            },
        ),
    ]

    for settings, expected_demo_mode, expected_providers in cases:
        app = create_app(settings)
        try:
            response = request_app(app, "GET", "/api/capabilities")
        finally:
            app.state.engine.dispose()

        assert response.status_code == 200
        payload = response.json()
        assert payload["max_upload_bytes"] == settings.max_upload_bytes
        assert isinstance(payload["supported_video_types"], list)
        assert payload["local_demo_mode"] is expected_demo_mode
        assert payload["ai_providers"] == expected_providers
