"""Database startup and metadata tests."""

import asyncio

from fastapi import FastAPI
from sqlalchemy import inspect
from sqlalchemy.orm import configure_mappers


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
