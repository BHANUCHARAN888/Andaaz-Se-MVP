"""Health and root endpoint tests."""

from fastapi import FastAPI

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
