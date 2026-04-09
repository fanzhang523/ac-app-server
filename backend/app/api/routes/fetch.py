import json
from fastapi import APIRouter, HTTPException, Response
from app.tools.azure import generate_blob_sas_url
from fastapi.responses import RedirectResponse
from app.api.deps import CurrentUser, SessionDep
from app.models import Video, Audio
from sqlmodel import select
from loguru import logger
from app.core.config import settings
router = APIRouter()

ENVIRONMENT = settings.ENVIRONMENT
VIDEO_BLOB_CONTAINER = "video-data-dev" if ENVIRONMENT in ("local", "staging") else settings.AZURE_STORAGE_CONTAINER_NAME
AUDIO_BLOB_CONTAINER = "audio-data"

@router.api_route("/videos/{id}/fetch", methods=["GET", "HEAD"])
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
        'thumbnail': f"{game_id}/{game_id}_thumbnail.jpg",
        'sprite': f"{game_id}/{game_id}_sprite.jpg",
        'webvtt': f"{game_id}/{game_id}_sprite.vtt",
        'mask': f"{game_id}/{game_id}-mask.mp4",
        'data': f"{game_id}/{game_id}-data.json",
        'auto_clipping': f"{game_id}/{game_id}-auto_clipping.json",
    }
    if type not in file_paths:
        error_message = { "status": "error", "data": {"message": "Invalid file type requested"}}
        raise HTTPException(status_code=400, detail=error_message)

    try:
        blob_path = file_paths[type]
        # JSON should be downloadable too; FE can fetch and parse
        sas_url = generate_blob_sas_url(
            blob_path,
            container_name=VIDEO_BLOB_CONTAINER,
            expiry_minutes=15,
            as_attachment=False,
        )
        response = RedirectResponse(url=sas_url, status_code=302)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response
    except Exception as e:
        logger.error(f"[Error: Failed to generate SAS URL]: {str(e)}")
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
    try:
        sas_url = generate_blob_sas_url(
            file_paths,
            container_name=AUDIO_BLOB_CONTAINER,
            expiry_minutes=15,
            as_attachment=False,
        )
        return RedirectResponse(url=sas_url, status_code=302)
    except Exception as e:
        logger.error(f"[Error: Failed to generate SAS URL for audio]: {str(e)}")
        error_message = { "status": "error", "data": {"message": str(e)}}
        raise HTTPException(status_code=500, detail=error_message)


