"""Video upload endpoint."""
from pathlib import Path
from uuid import UUID, uuid4
import logging
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session
from app.core.config import Settings
from app.database.session import get_session
from app.models.guest import Guest
from app.models.upload import Upload
from app.schemas.upload import UploadRead

logger=logging.getLogger(__name__); router=APIRouter()
ALLOWED={".mp4":{"video/mp4"},".mov":{"video/quicktime","video/x-quicktime","video/mp4"},".webm":{"video/webm"}}

def _signature_ok(extension: str, prefix: bytes) -> bool:
    if extension in {".mp4",".mov"}: return len(prefix)>=8 and prefix[4:8]==b"ftyp"
    return prefix.startswith(bytes((0x1A, 0x45, 0xDF, 0xA3)))

@router.post("/uploads",response_model=UploadRead,status_code=201,tags=["uploads"])
async def upload_video(request: Request,file: UploadFile=File(...),guest_id: UUID|None=Form(default=None),db: Session=Depends(get_session)) -> Upload:
    settings: Settings=request.app.state.settings
    original=Path(file.filename or "").name.strip()
    ext=Path(original).suffix.lower(); content_type=(file.content_type or "").lower()
    if ext not in ALLOWED or content_type not in ALLOWED.get(ext,set()):
        await file.close(); raise HTTPException(415,"Unsupported video format or MIME type")
    guest = db.query(Guest).filter(Guest.public_id == str(guest_id)).one_or_none() if guest_id is not None else None
    if guest_id is not None and guest is None:
        await file.close(); raise HTTPException(404,"Guest was not found")
    upload_id=str(uuid4()); stored_name=f"{upload_id}{ext}"; path=Path(settings.upload_dir)/stored_name
    path.parent.mkdir(parents=True,exist_ok=True); size=0; prefix=b""
    try:
        with path.open("xb") as output:
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>settings.max_upload_bytes: raise HTTPException(413,f"Video exceeds the {settings.max_upload_bytes} byte upload limit")
                if not prefix: prefix=chunk[:32]
                output.write(chunk)
        if size == 0: raise HTTPException(400,"Uploaded video is empty")
        if not _signature_ok(ext,prefix): raise HTTPException(415,"File content does not match the selected video format")
        guest=guest if guest is not None else Guest(display_name="Local guest")
        if guest_id is None: db.add(guest); db.flush()
        item=Upload(id=upload_id,guest_id=guest.id,filename=original[:255],content_type=content_type,size_bytes=size,storage_path=str(path.resolve()))
        db.add(item); db.commit(); db.refresh(item); return item
    except HTTPException:
        path.unlink(missing_ok=True); raise
    except OSError as exc:
        path.unlink(missing_ok=True); logger.exception("Video storage failed")
        raise HTTPException(500,"Could not store uploaded video") from exc
    except Exception as exc:
        path.unlink(missing_ok=True); db.rollback(); logger.exception("Video metadata could not be saved")
        raise HTTPException(500,"Could not save upload metadata") from exc
    finally: await file.close()
