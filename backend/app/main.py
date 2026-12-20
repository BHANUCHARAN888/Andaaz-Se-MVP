"""FastAPI application factory."""

from contextlib import asynccontextmanager
from app.services.durable_work import DurableDispatcher
from app.models.work_item import WorkItem
from sqlalchemy import select
from sqlalchemy import Engine, inspect, text
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.root import router as root_router
from app.api.routes.uploads import router as uploads_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.transcriptions import router as transcriptions_router
from app.api.routes.visual_analyses import router as visual_analyses_router
from app.api.routes.recipe_generations import router as recipe_generations_router
from app.api.routes.pipelines import router as pipelines_router
from app.api.routes.guests import router as guests_router
from app.api.routes.recipes import router as recipes_router
from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app.database.schema import require_application_schema
from app.services.derived_storage_factory import validate_derived_storage_settings
from app import models as _models  # noqa: F401 - import models to populate metadata
from app.models.job import Job, JobStatus
from app.models.upload import Upload, UploadStatus
from app.models.pipeline_run import PipelineRun
from app.models.transcript import Transcript
from app.models.visual_analysis import VisualAnalysis
from app.models.recipe_generation import RecipeGeneration
from datetime import datetime, timezone
from uuid import uuid4


def migrate_sqlite_schema(engine: Engine) -> None:
    """Apply idempotent additive schema changes to existing local SQLite databases."""
    if engine.dialect.name != "sqlite":
        return

    with engine.begin() as connection:
        guest_columns = {column["name"] for column in inspect(connection).get_columns("guests")}
        if "public_id" not in guest_columns:
            connection.execute(text("ALTER TABLE guests ADD COLUMN public_id VARCHAR(36)"))
        connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_guests_public_id ON guests (public_id)"))

        existing = {column["name"] for column in inspect(connection).get_columns("uploads")}
        for name, sql_type in (("width_px", "INTEGER"), ("height_px", "INTEGER"), ("frame_rate", "FLOAT"),
                               ("storage_provider", "VARCHAR(16) NOT NULL DEFAULT 'local'"), ("storage_bucket", "VARCHAR(255)")):
            if name not in existing:
                connection.execute(text(f"ALTER TABLE uploads ADD COLUMN {name} {sql_type}"))

        job_columns = {column["name"] for column in inspect(connection).get_columns("jobs")}
        if "result" not in job_columns:
            connection.execute(text("ALTER TABLE jobs ADD COLUMN result JSON"))

        additions = {
            "transcripts": (("requested_language_code", "VARCHAR(16)"),),
            "pipeline_runs": (("context", "JSON NOT NULL DEFAULT '{}'"),),
            "recipe_generations": (("context", "JSON NOT NULL DEFAULT '{}'"),),
            "recipes": (("ingredients", "JSON NOT NULL DEFAULT '[]'"),),
            "recipe_steps": (("spoken_phrase", "TEXT"), ("visual_cue", "TEXT"), ("confidence", "FLOAT"), ("uncertainty", "TEXT")),
            "evidence": (("source_reference", "VARCHAR(80)"), ("confidence", "FLOAT")),
        }
        for table, columns in additions.items():
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, sql_type in columns:
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_environment()
    validate_derived_storage_settings(app_settings)
    engine, session_factory = create_database(
        app_settings.database_url, pool_size=app_settings.db_pool_size,
        max_overflow=app_settings.db_max_overflow, pool_timeout=app_settings.db_pool_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if app_settings.environment == "production" or engine.dialect.name != "sqlite":
            require_application_schema(engine)
        if app_settings.environment == "development" and engine.dialect.name == "sqlite":
            existing_tables = set(inspect(engine).get_table_names())
            if "jobs" in existing_tables and "work_items" not in existing_tables:
                raise RuntimeError("Durable work schema is missing. Apply the approved Alembic migration before startup.")
            Base.metadata.create_all(bind=engine)
            # Additive SQLite migration for Phase 1 local databases; no data is removed.
            if engine.dialect.name == "sqlite":
                migrate_sqlite_schema(engine)
                # Run after the schema transaction; do not open a second SQLite connection while it holds a lock.
                from app.models.guest import Guest
                with session_factory() as guest_db:
                    for guest in guest_db.query(Guest).filter(Guest.public_id.is_(None)).all():
                        guest.public_id = str(uuid4())
                    guest_db.commit()
            # Recover rows left in active states by an unclean process termination.
            if app_settings.environment == "development":
                now = datetime.now(timezone.utc)
                with session_factory() as db:
                    for run in db.query(PipelineRun).filter(PipelineRun.status.in_(("queued", "processing")), PipelineRun.job_id.not_in(select(WorkItem.job_id))).all():
                        run.status = "failed"; run.stage = "failed"; run.error_details = "The previous backend process stopped before this stage completed. Retry the pipeline."
                        run.failed_stage = run.failed_stage or "interrupted"; run.completed_at = now; run.updated_at = now
                    for item in db.query(Transcript).filter(Transcript.status.in_(("queued", "uploading", "in_progress")), Transcript.job_id.not_in(select(WorkItem.job_id))).all():
                        item.status = "failed"; item.error_details = "The previous backend process stopped before transcription completed."; item.completed_at = now
                    for item in db.query(VisualAnalysis).filter(VisualAnalysis.status.in_(("queued", "processing")), VisualAnalysis.job_id.not_in(select(WorkItem.job_id))).all():
                        item.status = "failed"; item.error_details = "The previous backend process stopped before visual analysis completed."; item.completed_at = now
                    for item in db.query(RecipeGeneration).filter(RecipeGeneration.status.in_(("queued", "processing")), RecipeGeneration.job_id.not_in(select(WorkItem.job_id))).all():
                        item.status = "failed"; item.error_details = "The previous backend process stopped before recipe generation completed."; item.completed_at = now
                    for job in db.query(Job).filter(Job.status.in_((JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.EXTRACTING_AUDIO.value, JobStatus.SAMPLING_FRAMES.value, JobStatus.READY_FOR_TRANSCRIPTION.value)), Job.id.not_in(select(WorkItem.job_id))).all():
                        job.status = JobStatus.FAILED.value; job.error_message = "The previous backend process stopped before video preprocessing completed."; job.completed_at = now
                        upload = db.get(Upload, job.upload_id)
                        if upload:
                            upload.status = UploadStatus.FAILED
                    db.commit()
        application.state.executor = DurableDispatcher(session_factory, app_settings)
        application.state.executor.start()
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
    application.include_router(pipelines_router, prefix=app_settings.api_prefix)
    application.include_router(guests_router, prefix=app_settings.api_prefix)
    application.include_router(recipes_router, prefix=app_settings.api_prefix)
    return application


app = create_app()
