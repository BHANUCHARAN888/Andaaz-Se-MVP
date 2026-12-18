"""Basic API availability endpoints."""

from fastapi import APIRouter
from fastapi import Request
from app.api.routes.uploads import ALLOWED

router = APIRouter()


@router.get("/", tags=["system"])
def api_root() -> dict[str, str]:
    return {"name": "Andaaz Se API", "status": "ready"}


@router.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/capabilities", tags=["system"])
def capabilities(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "max_upload_bytes": settings.max_upload_bytes,
        "supported_video_types": [
            {"extension": extension, "mime_types": sorted(mime_types)}
            for extension, mime_types in ALLOWED.items()
        ],
        "local_demo_mode": settings.local_demo_mode,
        "ai_providers": {
            "transcription": settings.resolved_transcription_provider(),
            "visual_analysis": settings.resolved_visual_analysis_provider(),
            "recipe_generation": settings.resolved_recipe_generation_provider(),
        },
    }
