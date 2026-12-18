"""Database startup and metadata tests."""

import asyncio
import gc
from pathlib import Path
import warnings

from fastapi import FastAPI
from sqlalchemy import inspect
from sqlalchemy.orm import configure_mappers

from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models.guest import Guest


def test_database_tables_created_on_local_startup(test_app: FastAPI) -> None:
    async def read_table_names() -> set[str]:
        async with test_app.router.lifespan_context(test_app):
            configure_mappers()
            return set(inspect(test_app.state.engine).get_table_names())

    table_names = asyncio.run(read_table_names())

    assert {
        "guests",
        "uploads",
        "jobs",
        "recipes",
        "recipe_steps",
        "evidence",
    }.issubset(table_names)


def test_sqlite_engine_disposal_emits_no_resource_warnings(tmp_path: Path) -> None:
    def exercise_and_dispose() -> None:
        app = create_app(Settings(database_url=f"sqlite:///{tmp_path / 'cleanup.sqlite'}"))
        try:
            with app.state.engine.begin() as connection:
                Base.metadata.create_all(bind=connection)
            with app.state.session_factory() as db:
                db.add(Guest(display_name="Cleanup check"))
                db.commit()
        finally:
            app.state.engine.dispose()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        exercise_and_dispose()
        gc.collect()

    assert [item for item in caught if issubclass(item.category, ResourceWarning)] == []
