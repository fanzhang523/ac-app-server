import json
from fastapi import APIRouter, HTTPException, Response
from app.tools.azure import download_blob_content
from fastapi.responses import JSONResponse
from app.api.deps import CurrentUser, SessionDep
from app.models import Video, Audio
from sqlmodel import select
from loguru import logger
from app.core.config import settings
router = APIRouter()

ENVIRONMENT = settings.ENVIRONMENT
# BLOB_CONTAINER = "video-data-dev" if ENVIRONMENT in ("local", "staging") else "video-data"
VIDEO_BLOB_CONTAINER = "video-data"
AUDIO_BLOB_CONTAINER = "audio-data"

@router.get("/videos/{id}/fetch")
def fetch_file(
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    type: str
):
    logger.debug(f"{ENVIRONMENT} Fetching file for {VIDEO_BLOB_CONTAINER}")
    video = session.exec(select(Video).where(Video.id == id)).one()
    video_extension = video.video_name_extension
    # remove the last \n
    game_id = video.game_id.strip()
    file_paths = {
        'video': f"{game_id}/{game_id}.{video_extension}",
        'mask': f"{game_id}/{game_id}-mask.mp4",
        'data': f"{game_id}/{game_id}-data.json",
    }
    if type not in file_paths:
        error_message = { "status": "error", "data": {"message": "Invalid file type requested"}}
        raise HTTPException(status_code=400, detail=error_message)

    try:
        content, content_type = download_blob_content(file_paths[type], VIDEO_BLOB_CONTAINER)
        
        if content_type == 'application/json':
            return JSONResponse(content=content)
        return Response(content=content, media_type=content_type)
            
    except Exception as e:
        logger.error(f"[Error: Failed to fetch blob]: {str(e)}")
        error_message = { "status": "error", "data": {"message": str(e)}}
        raise HTTPException(status_code=500, detail=error_message)


@router.get("/audios/{id}/fetch")
def fetch_audio_file(
    session: SessionDep,
    current_user: CurrentUser,
    id: str,
):
    audio = session.exec(select(Audio).where(Audio.id == id)).one()
    audio_name = audio.audio_title
    file_paths = f"{id}/{audio_name}"
    content, content_type = download_blob_content(file_paths, AUDIO_BLOB_CONTAINER)
    return Response(content=content, media_type=content_type)


