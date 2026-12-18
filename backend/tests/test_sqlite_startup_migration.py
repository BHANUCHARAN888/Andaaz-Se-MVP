from uuid import uuid4

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database.base import Base
from app.database.session import create_database
from app.main import create_app, migrate_sqlite_schema
from app.models.guest import Guest
from app.models.job import Job
from app.models.transcript import Transcript
from app.models.upload import Upload


def test_startup_migration_adds_nullable_transcript_language_column_idempotently(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'legacy-transcripts.sqlite'}"
    engine, session_factory = create_database(database_url)
    Base.metadata.create_all(bind=engine)

    with session_factory() as db:
        guest = Guest(display_name="Existing family")
        db.add(guest)
        db.flush()
        upload = Upload(
            guest_id=guest.id,
            filename="family.mp4",
            content_type="video/mp4",
            size_bytes=20,
            storage_path=str(tmp_path / "family.mp4"),
        )
        db.add(upload)
        db.flush()
        job = Job(upload_id=upload.id, status="completed")
        db.add(job)
        db.flush()
        transcript_id = str(uuid4())
        db.commit()

    # Recreate the legacy shape and an existing transcript row without touching
    # any other table or data.
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE transcripts DROP COLUMN requested_language_code"))
        connection.execute(
            text("""INSERT INTO transcripts
                (id, job_id, status, text, segments, detected_languages, aws_job_id, error_details)
                VALUES (:id, :job_id, 'completed', 'Thoda sa ghee', '[]', '[]', NULL, NULL)"""),
            {"id": transcript_id, "job_id": job.id},
        )

    # Exercise the same synchronous migration used by application startup more
    # than once to prove it is safe to rerun.
    migrate_sqlite_schema(engine)
    migrate_sqlite_schema(engine)

    columns = {column["name"]: column for column in inspect(engine).get_columns("transcripts")}
    assert columns["requested_language_code"]["type"].length == 16
    assert columns["requested_language_code"]["nullable"] is True
    with Session(engine) as db:
        row = db.get(Transcript, transcript_id)
        assert row is not None
        assert row.text == "Thoda sa ghee"
        assert row.status == "completed"
        assert row.requested_language_code is None
        assert db.query(Guest).count() == 1
        assert db.query(Upload).count() == 1
        assert db.query(Job).count() == 1

    # Verify the application uses the migrated existing database URL.
    app = create_app(Settings(database_url=database_url))
    assert app.state.engine.url.database == engine.url.database
    app.state.engine.dispose()
    engine.dispose()
