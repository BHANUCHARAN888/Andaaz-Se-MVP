"""Read-only production schema checks."""
from sqlalchemy import Engine, inspect

from app.database.base import Base


def require_application_schema(engine: Engine) -> None:
    # Model registration must precede inspection.
    import app.models  # noqa: F401

    with engine.connect() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        missing = sorted(set(Base.metadata.tables) - tables)
        columns = []
        for name, table in Base.metadata.tables.items():
            if name in tables:
                present = {column["name"] for column in inspector.get_columns(name)}
                columns.extend(f"{name}.{column.name}" for column in table.columns if column.name not in present)
    if missing or columns:
        details = ", ".join([*(f"table {name}" for name in missing), *sorted(columns)])
        raise RuntimeError(f"Database schema is incomplete ({details}). Run the approved Alembic migrations before startup.")
