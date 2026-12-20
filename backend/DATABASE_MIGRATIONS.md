# Database migrations

Run commands from the backend directory with the project virtual environment active.
Set DATABASE_URL explicitly in the operator's process to the intended database.
Use a new, empty database for the initial revision.

    python -m alembic -c alembic.ini upgrade head
    python -m alembic -c alembic.ini current

The initial revision creates the current application tables. It refuses to run
against an existing application schema. Do not stamp an existing database
without separately comparing its full schema, constraints, and indexes with
the baseline and obtaining approval. Back up and rehearse any adoption on a copy.

Production startup checks required tables and columns without changing them.
Development retains the existing SQLite initialization and additive migration.
PostgreSQL uses Psycopg 3 for unqualified postgresql:// or postgres:// URLs.
DB_POOL_SIZE (5), DB_MAX_OVERFLOW (2), and DB_POOL_TIMEOUT_SECONDS (30)
bound PostgreSQL connections per application process.

Destructive downgrades are disabled. Restore a verified backup under an
approved recovery plan. Future revisions must be reviewed before application.
