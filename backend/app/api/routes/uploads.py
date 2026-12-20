"""Video upload endpoint."""
from pathlib import Path
from uuid import UUID, uuid4
import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.database.session import get_session
from app.models.guest import Guest
from app.models.upload import Upload
from app.schemas.upload import UploadRead
from app.services.video_storage import create_video_storage

logger = logging.getLogger(__name__)
router = APIRouter()
ALLOWED = {
    ".mp4": {"video/mp4"},
    ".mov": {"video/quicktime", "video/x-quicktime", "video/mp4"},
    ".webm": {"video/webm"},
}


def _signature_ok(extension: str, prefix: bytes) -> bool:
    if extension in {".mp4", ".mov"}:
        return len(prefix) >= 8 and prefix[4:8] == b"ftyp"
    return prefix.startswith(bytes((0x1A, 0x45, 0xDF, 0xA3)))


def _inspect_upload(source) -> tuple[int, bytes]:
    # Starlette supplies a seekable spooled file. Measure the actual contents
    # and rewind it before handing the same stream to the storage adapter.
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    prefix = source.read(32)
    source.seek(0)
    return size, prefix


@router.post("/uploads", response_model=UploadRead, status_code=201, tags=["uploads"])
async def upload_video(
    request: Request, file: UploadFile = File(...),
    guest_id: UUID | None = Form(default=None), db: Session = Depends(get_session),
) -> Upload:
    settings: Settings = request.app.state.settings
    original = Path(file.filename or "").name.strip()
    ext = Path(original).suffix.lower()
    content_type = (file.content_type or "").lower()
    if ext not in ALLOWED or content_type not in ALLOWED.get(ext, set()):
        await file.close()
        raise HTTPException(415, "Unsupported video format or MIME type")
    guest = db.query(Guest).filter(Guest.public_id == str(guest_id)).one_or_none() if guest_id is not None else None
    if guest_id is not None and guest is None:
        await file.close()
        raise HTTPException(404, "Guest was not found")

    upload_id = uuid4()
    location = None
    storage = None
    committed = False
    try:
        size, prefix = await run_in_threadpool(_inspect_upload, file.file)
        if size > settings.max_upload_bytes:
            raise HTTPException(413, f"Video exceeds the {settings.max_upload_bytes} byte upload limit")
        if size == 0:
            raise HTTPException(400, "Uploaded video is empty")
        if not _signature_ok(ext, prefix):
            raise HTTPException(415, "File content does not match the selected video format")
        storage = create_video_storage(settings)
        location = await run_in_threadpool(storage.save, file.file, original, content_type, object_id=upload_id)

        if guest is None:
            guest = Guest(display_name="Local guest")
            db.add(guest)
            db.flush()
        item = Upload(
            id=str(upload_id), guest_id=guest.id, filename=original[:255],
            content_type=content_type, size_bytes=size, storage_path=location.path,
            storage_provider=location.provider, storage_bucket=location.bucket,
        )
        db.add(item)
        db.commit()
        committed = True
        db.refresh(item)
        return item
    except HTTPException:
        raise
    except Exception as exc:
        if not committed:
            db.rollback()
            # Only compensate an object created by this request.
            if storage is not None and location is not None:
                try:
                    await run_in_threadpool(storage.delete, location)
                except Exception:
                    logger.exception("Could not clean up uncommitted video upload")
        logger.exception("Video upload failed")
        raise HTTPException(500, "Could not store uploaded video or save upload metadata") from exc
    finally:
        await file.close()
