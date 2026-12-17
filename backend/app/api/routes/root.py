"""Basic API availability endpoints."""

from fastapi import APIRouter

router = APIRouter()


@router.get("/", tags=["system"])
def api_root() -> dict[str, str]:
    return {"name": "Andaaz Se API", "status": "ready"}


@router.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}
