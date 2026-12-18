import asyncio
from inspect import Parameter, signature
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.api.routes.transcriptions import get_transcription, start_transcription
from app.api.routes.visual_analyses import get_visual_analysis, start_visual_analysis
from app.core.config import Settings
from app.database.base import Base
from app.main import create_app
from app.models.guest import Guest
from app.models.job import Job
from app.models.transcript import Transcript
from app.models.upload import Upload
from app.models.visual_analysis import VisualAnalysis


class _QueueRecorder:
    def __init__(self) -> None:
        self.tasks: list[tuple] = []

    def submit(self, *args) -> None:
        self.tasks.append(args)

    def shutdown(self, *args, **kwargs) -> None:
        pass


def test_transcript_get_requires_guest_and_checks_job_ownership(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{tmp_path / 'transcript-guest.sqlite'}"))
    try:
        with app.state.engine.begin() as connection:
            Base.metadata.create_all(bind=connection)
        assert signature(get_transcription).parameters["guest_id"].default is Parameter.empty
        assert signature(start_transcription).parameters["guest_id"].default is Parameter.empty
        assert signature(start_visual_analysis).parameters["guest_id"].default is Parameter.empty
        assert signature(get_visual_analysis).parameters["guest_id"].default is Parameter.empty

        with app.state.session_factory() as db:
            guest = Guest(display_name="Family")
            other_guest = Guest(display_name="Other family")
            db.add_all([guest, other_guest])
            db.flush()
            upload = Upload(guest_id=guest.id, filename="family.mp4", content_type="video/mp4", size_bytes=10, storage_path=str(tmp_path / "family.mp4"))
            db.add(upload)
            db.flush()
            job = Job(upload_id=upload.id, status="completed")
            db.add(job)
            db.flush()
            transcript = Transcript(job_id=job.id, status="completed", segments=None)
            db.add(transcript)
            db.commit()

            assert get_transcription(job.id, UUID(guest.public_id), db).id == transcript.id
            with pytest.raises(HTTPException) as error:
                get_transcription(job.id, UUID(other_guest.public_id), db)
            assert error.value.status_code == 404
    finally:
        app.state.engine.dispose()


def test_debug_endpoints_enforce_guest_ownership_and_prevent_unauthorized_queueing(tmp_path):
    audio_path = tmp_path / "audio" / "clip.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFFdemo")
    frame_path = tmp_path / "frames" / "0000.jpg"
    frame_path.parent.mkdir(parents=True, exist_ok=True)
    frame_path.write_bytes(b"\xff\xd8\xff\xd9")

    settings = Settings(
        local_demo_mode=True,
        transcription_provider="demo",
        visual_analysis_provider="demo",
        database_url=f"sqlite:///{tmp_path / 'debug-scope.sqlite'}",
        audio_dir=tmp_path / "audio",
        frames_dir=tmp_path / "frames",
    )
    app = create_app(settings)

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            queue = _QueueRecorder()
            app.state.executor = queue

            with app.state.session_factory() as db:
                owner = Guest(display_name="Owner")
                other = Guest(display_name="Other")
                db.add_all([owner, other])
                db.flush()
                upload = Upload(
                    guest_id=owner.id,
                    filename="family.mp4",
                    content_type="video/mp4",
                    size_bytes=12,
                    storage_path=str(tmp_path / "family.mp4"),
                )
                db.add(upload)
                db.flush()
                job = Job(
                    upload_id=upload.id,
                    status="completed",
                    result={
                        "audio_path": str(audio_path),
                        "frames": [{"timestamp_seconds": 0.0, "path": str(frame_path)}],
                    },
                )
                db.add(job)
                db.commit()
                owner_id, other_id, job_id = owner.public_id, other.public_id, job.id

            unknown_guest_id = str(uuid4())
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                # 1. Missing guest_id -> 422, nothing queued.
                assert (await client.post(f"/api/jobs/{job_id}/transcription", json={})).status_code == 422
                assert (await client.post(f"/api/jobs/{job_id}/visual-analysis", json={})).status_code == 422
                assert (await client.get(f"/api/jobs/{job_id}/visual-analysis")).status_code == 422

                # 2. Invalid guest_id -> 422, nothing queued.
                assert (
                    await client.post(f"/api/jobs/{job_id}/transcription", params={"guest_id": "not-a-uuid"}, json={})
                ).status_code == 422
                assert (
                    await client.post(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": "not-a-uuid"}, json={})
                ).status_code == 422
                assert (
                    await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": "not-a-uuid"})
                ).status_code == 422

                # 3. Cross-guest & unknown-guest -> 404, nothing queued.
                for bad_guest in (other_id, unknown_guest_id):
                    assert (
                        await client.post(f"/api/jobs/{job_id}/transcription", params={"guest_id": bad_guest}, json={})
                    ).status_code == 404
                    assert (
                        await client.post(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": bad_guest}, json={})
                    ).status_code == 404
                    assert (
                        await client.get(f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": bad_guest})
                    ).status_code == 404

                # 4. Nonexistent job -> 404, nothing queued.
                assert (
                    await client.post("/api/jobs/nonexistent-job/transcription", params={"guest_id": owner_id}, json={})
                ).status_code == 404
                assert (
                    await client.post("/api/jobs/nonexistent-job/visual-analysis", params={"guest_id": owner_id}, json={})
                ).status_code == 404
                assert (
                    await client.get("/api/jobs/nonexistent-job/visual-analysis", params={"guest_id": owner_id})
                ).status_code == 404

                assert queue.tasks == []
                with app.state.session_factory() as db:
                    assert db.query(Transcript).filter_by(job_id=job_id).one_or_none() is None
                    assert db.query(VisualAnalysis).filter_by(job_id=job_id).one_or_none() is None

                # 5. Owning guest succeeds on all endpoints and queues exactly once per stage.
                t_res = await client.post(
                    f"/api/jobs/{job_id}/transcription", params={"guest_id": owner_id}, json={}
                )
                v_res = await client.post(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": owner_id}, json={}
                )
                assert t_res.status_code == 202
                assert v_res.status_code == 202
                assert len(queue.tasks) == 2

                v_get_owner = await client.get(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": owner_id}
                )
                assert v_get_owner.status_code == 200
                assert v_get_owner.json()["id"] == v_res.json()["id"]

                # 6. Cross-guest still cannot read created visual analysis.
                v_get_other = await client.get(
                    f"/api/jobs/{job_id}/visual-analysis", params={"guest_id": other_id}
                )
                assert v_get_other.status_code == 404

    try:
        asyncio.run(exercise())
    finally:
        app.state.engine.dispose()
