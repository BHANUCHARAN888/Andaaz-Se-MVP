"""FastAPI application factory."""

from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import inspect, text
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.root import router as root_router
from app.api.routes.uploads import router as uploads_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.transcriptions import router as transcriptions_router
from app.api.routes.visual_analyses import router as visual_analyses_router
from app.api.routes.recipe_generations import router as recipe_generations_router
from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app import models as _models  # noqa: F401 - import models to populate metadata


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_environment()
    engine, session_factory = create_database(app_settings.database_url)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if app_settings.environment == "development":
            Base.metadata.create_all(bind=engine)
            # Additive SQLite migration for Phase 1 local databases; no data is removed.
            if engine.dialect.name == "sqlite":
                with engine.begin() as connection:
                    existing={column["name"] for column in inspect(connection).get_columns("uploads")}
                    for name, sql_type in (("width_px","INTEGER"),("height_px","INTEGER"),("frame_rate","FLOAT")):
                        if name not in existing: connection.execute(text(f"ALTER TABLE uploads ADD COLUMN {name} {sql_type}"))
                    job_columns={column["name"] for column in inspect(connection).get_columns("jobs")}
                    if "result" not in job_columns: connection.execute(text("ALTER TABLE jobs ADD COLUMN result JSON"))
                    additions = {
                        "recipes": (("ingredients", "JSON NOT NULL DEFAULT '[]'"),),
                        "recipe_steps": (("spoken_phrase", "TEXT"), ("visual_cue", "TEXT"), ("confidence", "FLOAT"), ("uncertainty", "TEXT")),
                        "evidence": (("source_reference", "VARCHAR(80)"), ("confidence", "FLOAT")),
                    }
                    for table, columns in additions.items():
                        existing = {column["name"] for column in inspect(connection).get_columns(table)}
                        for name, sql_type in columns:
                            if name not in existing:
                                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
        application.state.executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix="andaaz-media")
        yield
        application.state.executor.shutdown(wait=True,cancel_futures=True)
        engine.dispose()

    application = FastAPI(
        title=app_settings.app_name,
        lifespan=lifespan,
    )
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.settings = app_settings
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(app_settings.cors_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(root_router, prefix=app_settings.api_prefix)
    application.include_router(uploads_router, prefix=app_settings.api_prefix)
    application.include_router(jobs_router, prefix=app_settings.api_prefix)
    application.include_router(transcriptions_router, prefix=app_settings.api_prefix)
    application.include_router(visual_analyses_router, prefix=app_settings.api_prefix)
    application.include_router(recipe_generations_router, prefix=app_settings.api_prefix)
    return application


app = create_app()
