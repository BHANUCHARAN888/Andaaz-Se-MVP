"""Shared isolated app fixture."""

from collections.abc import Iterator
import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.core.config import Settings
from app.main import create_app

if sys.platform == "win32":
    # The managed Windows runner blocks ProactorEventLoop's TCP socketpair fallback.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture
def test_app(tmp_path: Path) -> Iterator[FastAPI]:
    app = create_app(
        Settings(
            app_name="Andaaz Se API Test",
            environment="development",
            api_prefix="/api",
            database_url=f"sqlite:///{tmp_path / 'test.db'}",
            cors_origins=("http://localhost:5173",),
        )
    )
    try:
        yield app
    finally:
        app.state.engine.dispose()


def request_app(
    test_app: FastAPI,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
) -> Response:
    async def send_request() -> Response:
        async with test_app.router.lifespan_context(test_app):
            async with AsyncClient(
                transport=ASGITransport(app=test_app), base_url="http://testserver"
            ) as client:
                return await client.request(method, path, headers=headers)

    return asyncio.run(send_request())


@pytest.fixture(autouse=True)
def drive_durable_work_in_tests(monkeypatch):
    # Drive the real database claim path synchronously for deterministic API tests.
    from app.services.durable_work import DurableDispatcher
    monkeypatch.setattr(DurableDispatcher, "start", lambda self: None)
    monkeypatch.setattr(DurableDispatcher, "submit", lambda self, function, *args: function(*args))
