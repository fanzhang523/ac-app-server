import uuid
import asyncio
from datetime import datetime
from typing import Any, Optional

from loguru import logger
import requests
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel
from sqlmodel import select, Session

from app.api.deps import CurrentUser, SessionDep
from app.api.routes.videos import create_video
from app.api.utils.upload_utils import (
    generate_video_id,
    get_auto_clipping_data_to_load,
    get_auto_clipping_processing_status,
)
from app.models import Video, VideoCreate, UploadPublic, ProgressPublic, VideoType, PipelineType
from app.core.config import settings
from app.core.db import engine
from app.tools.azure import smart_upload_from_url
from app.tools.url_detector import detect_platform, CloudPlatform
from app.tools.cloud_downloaders import GoogleDriveDownloader, DropboxDownloader
from app.tools.queue_service import get_queue_service
from app.socket_manager import upload_progress_manager

router = APIRouter()

ENVIRONMENT = settings.ENVIRONMENT
ORCHESTRATOR_APP_URL = "http://172.17.0.1:5000" if ENVIRONMENT == "local" else settings.ORCHESTRATOR_APP_URL
BLOB_CONTAINER = "video-data-dev" if ENVIRONMENT in ("local", "staging") else "video-data"
# BLOB_CONTAINER = settings.AZURE_STORAGE_CONTAINER_NAME


class AutoClippingCompleteRequest(BaseModel):
    video_id: str
    file_name: str
    file_ext: str
    project_id: Optional[str] = None


class AutoClippingUrlRequest(BaseModel):
    url: str
    project_id: Optional[str] = None
    sports_type: str
    target_user_email: Optional[str] = None
    video_duration: Optional[float] = None
    upload_id: Optional[str] = None


class AutoClippingUrlResponse(BaseModel):
    upload_id: str
    status: str  # "started" | "error"
    message: Optional[str] = None


@router.post("/videos/auto-clipping/complete", response_model=UploadPublic)
async def complete_auto_clipping_upload(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: AutoClippingCompleteRequest,
) -> Any:
    """
    Complete upload for the auto-clipping pipeline.
    Reuses the same init upload (SAS URL) but creates an auto-clipping
    video record and submits to the auto-clipping orchestrator endpoint.
    """
    logger.info(f"[Auto clipping complete] - video_id: {request_data.video_id}")

    video_name_ext = f"{request_data.video_id}.{request_data.file_ext}"

    # Create video record
    # video type is SOURCE for auto-clipping videos, but they get special processing status and data_to_load
    # sport type is hardcoded to basketball for now since that's the only sport we support for auto-clipping, but can be extended in the future if needed
    video_in = VideoCreate(
        title=request_data.file_name,
        video_name_extension=request_data.file_ext,
        game_id=request_data.video_id,
        user_id=current_user.id,
        video_upload_dt=datetime.now(),
        project_id=request_data.project_id,
        video_type=VideoType.SOURCE,
        pipeline_type=PipelineType.AUTO_CLIP,
        sport_type="basketball", # request_data.sports_type
        tags=[],
        video_start_frame=None,
        video_max_frame=None,
        video_fps=None,
        video_duration=None,
        video_width=None,
        video_height=None,
        video_player_meta=[],
        video_processing_status=get_auto_clipping_processing_status(),
        video_data_to_load=get_auto_clipping_data_to_load(),
    )
    video_create = create_video(
        session=session, 
        current_user=current_user, 
        video_in=video_in
    )
    video_db_id = video_create.id
    logger.info(f"[Created auto clipping video record] - video_id: {request_data.video_id}, db_id: {video_db_id}")

    # Submit to auto-clipping orchestrator
    try:
        url = f"{ORCHESTRATOR_APP_URL}/submit_auto_clipping"
        params = {
            "video_id": request_data.video_id,
            "video_name_ext": video_name_ext,
            "priority": current_user.tier,
            "blob_container": BLOB_CONTAINER,
        }
        response = requests.get(url, params=params)

        if response.status_code != 200:
            logger.error(f"[Orchestrator error] - {response.text}")
            _cleanup_video(session, video_db_id)
            raise HTTPException(
                status_code=response.status_code,
                detail={"status": "error", "data": {"message": "Failed to start auto clipping"}},
            )

        logger.info(f"[Submitted auto clipping task] - video_id: {request_data.video_id}")

    except requests.exceptions.RequestException as e:
        logger.error(f"[Orchestrator connection error] - {str(e)}")
        _cleanup_video(session, video_db_id)
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": "Failed to connect to processing server"}},
        )

    video_info = {
        "id": video_db_id,
        "game_id": request_data.video_id,
        "title": request_data.file_name,
        "video_data_to_load": video_in.video_data_to_load,
    }
    return UploadPublic(data=[video_info], status="success")


@router.get("/videos/{id}/auto-clipping/progress")
async def get_auto_clipping_progress(
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
) -> ProgressPublic:
    """
    Get progress for an auto-clipping video.
    Returns per-task breakdown derived from the video's own data_to_load,
    so it automatically covers any tasks added to the pipeline.
    """
    try:
        video = session.exec(select(Video).where(Video.id == id)).first()
    except Exception:
        raise HTTPException(status_code=404, detail={"status": "error", "data": {"message": "Video not found"}})
    if not video:
        raise HTTPException(status_code=404, detail={"status": "error", "data": {"message": "Video not found"}})
    if video.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail={"status": "error", "data": {"message": "Access denied"}})

    queue_service = get_queue_service()
    progress_data = video.video_processing_progress or {}
    status_dict = video.video_processing_status or {}
    overall = status_dict.get("overall", "pending")
    tasks = video.video_data_to_load or []

    # Per-task progress breakdown with queue position for pending tasks
    task_progress = {}
    for task in tasks:
        name = task["type"]
        task_status = task.get("status", "pending")
        pct = progress_data.get(name, 0)
        task_info = {
            "status": task_status,
            "progress": max(0, min(1, pct / 100)),
        }

        if task_status == "pending":
            task_id = queue_service.get_task_id(name, video.game_id)
            if task_id:
                position = queue_service.get_task_position(name, task_id)
                print(f"Task position: {position}")
                task_info["position"] = position if position != float('inf') else "unknown"
            else:
                task_info["position"] = "unknown"

        task_progress[name] = task_info

    # Aggregate overall progress
    if task_progress:
        overall_pct = sum(t["progress"] for t in task_progress.values()) / len(task_progress)
    else:
        overall_pct = 0.0

    # Derive response status
    if "Error" in overall:
        resp_status = "error"
    elif overall == "All completed":
        resp_status = "finished"
    elif overall in ("pending", "Not started"):
        resp_status = "pending"
    else:
        resp_status = "ongoing"

    return ProgressPublic(
        data={
            "progress": round(overall_pct, 4),
            "tasks": task_progress,
        },
        status=resp_status,
    )


@router.post("/videos/auto-clipping/url", response_model=AutoClippingUrlResponse)
async def auto_clipping_from_url(
    background_tasks: BackgroundTasks,
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: AutoClippingUrlRequest,
) -> Any:
    """
    Upload a video from URL and submit it to the auto-clipping pipeline.
    Same download flow as normal URL upload, but submits to /submit_auto_clipping
    instead of /pre_check.
    """
    upload_id = request_data.upload_id or str(uuid.uuid4())

    detection = detect_platform(request_data.url)
    if detection.platform == CloudPlatform.UNSUPPORTED:
        raise HTTPException(
            status_code=400,
            detail={"status": "error", "message": "Unsupported URL: could not detect video source"},
        )

    # Handle target user
    actual_user = current_user
    if request_data.target_user_email:
        from app.api.routes.upload import create_new_user_from_email
        actual_user = create_new_user_from_email(request_data.target_user_email, session)

    background_tasks.add_task(
        _process_auto_clipping_url_upload,
        upload_id=upload_id,
        url=request_data.url,
        platform=detection.platform,
        video_id_hint=detection.video_id,
        direct_download_url=detection.direct_download_url,
        project_id=request_data.project_id,
        sports_type=request_data.sports_type,
        video_duration=request_data.video_duration,
        user_id=actual_user.id,
        user_tier=actual_user.tier,
    )

    return AutoClippingUrlResponse(
        upload_id=upload_id,
        status="started",
        message="Upload started. Listen to socket events for progress.",
    )


async def _process_auto_clipping_url_upload(
    upload_id: str,
    url: str,
    platform: CloudPlatform,
    video_id_hint: Optional[str],
    direct_download_url: Optional[str],
    project_id: Optional[str],
    sports_type: str,
    video_duration: Optional[float],
    user_id: int,
    user_tier: int,
):
    """Background task: download video from URL, create record, submit to auto-clipping."""
    from app.models import User
    import queue
    import threading

    video_id = generate_video_id()
    file_ext = "mp4"
    blob_path_prefix = f"{video_id}/{video_id}"
    loop = asyncio.get_event_loop()

    progress_queue: queue.Queue = queue.Queue()
    download_complete = threading.Event()

    async def progress_emitter():
        while not download_complete.is_set() or not progress_queue.empty():
            try:
                bytes_uploaded, total_bytes, percentage = progress_queue.get_nowait()
                await upload_progress_manager.emit_upload_progress(upload_id, bytes_uploaded, total_bytes, percentage)
            except queue.Empty:
                await asyncio.sleep(0.1)
            except Exception as e:
                logger.warning(f"[Auto clipping URL] Progress emitter error: {e}")

    emitter_task = asyncio.create_task(progress_emitter())

    try:
        def on_progress(bytes_uploaded: int, total_bytes: int, percentage: float):
            progress_queue.put((bytes_uploaded, total_bytes, percentage))

        filename = url.split("/")[-1] or "video"
        await upload_progress_manager.emit_upload_started(upload_id, filename, 0)

        upload_result = None
        video_title = None

        if platform == CloudPlatform.YOUTUBE:
            await upload_progress_manager.emit_upload_error(
                upload_id,
                "YOUTUBE_NOT_SUPPORTED:YouTube videos must be downloaded manually from YouTube Studio",
            )
            return

        elif platform == CloudPlatform.GOOGLE_DRIVE:
            downloader = GoogleDriveDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    file_id=video_id_hint,
                    blob_path_prefix=blob_path_prefix,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress,
                ),
            )
            if download_result.success:
                upload_result = {"success": True, "filename": download_result.filename, "size_bytes": download_result.size_bytes}
                video_title = download_result.title
            else:
                upload_result = {"success": False, "error": download_result.error}

        elif platform == CloudPlatform.DROPBOX:
            downloader = DropboxDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    url=direct_download_url or url,
                    blob_path_prefix=blob_path_prefix,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress,
                ),
            )
            if download_result.success:
                upload_result = {"success": True, "filename": download_result.filename, "size_bytes": download_result.size_bytes}
                video_title = download_result.title
            else:
                upload_result = {"success": False, "error": download_result.error}

        else:
            blob_path = f"{blob_path_prefix}.{file_ext}"
            upload_result = await loop.run_in_executor(
                None,
                lambda: smart_upload_from_url(
                    source_url=url,
                    blob_path=blob_path,
                    container_name=BLOB_CONTAINER,
                    content_type="video/mp4",
                    chunk_size=4 * 1024 * 1024,
                    max_size_bytes=2 * 1024 * 1024 * 1024,
                    progress_callback=on_progress,
                ),
            )

        if not upload_result["success"]:
            logger.error(f"[Auto clipping URL failed] - upload_id: {upload_id}, error: {upload_result.get('error')}")
            await upload_progress_manager.emit_upload_error(upload_id, upload_result.get("error", "Upload failed"))
            return

        video_filename = upload_result.get("filename", f"Video-{video_id}")
        if "." in video_filename:
            file_ext = video_filename.split(".")[-1]
        if not video_title:
            video_title = video_filename.rsplit(".", 1)[0] if "." in video_filename else video_filename

        logger.info(f"[Auto clipping URL blob complete] - upload_id: {upload_id}, video_id: {video_id}")

        # Create video record with auto-clipping status
        with Session(engine) as db:
            current_user = db.get(User, user_id)
            video_in = VideoCreate(
                title=video_title,
                video_name_extension=file_ext,
                game_id=video_id,
                user_id=user_id,
                video_upload_dt=datetime.now(),
                project_id=project_id,
                video_type=VideoType.SOURCE,
                pipeline_type=PipelineType.AUTO_CLIP,
                sport_type=sports_type,
                tags=[],
                video_duration=video_duration,
                video_processing_status=get_auto_clipping_processing_status(),
                video_data_to_load=get_auto_clipping_data_to_load(),
            )
            video_record = create_video(session=db, current_user=current_user, video_in=video_in)
            video_db_id = video_record.id

        logger.info(f"[Created auto clipping record] - upload_id: {upload_id}, video_id: {video_id}, db_id: {video_db_id}")

        # Submit to auto-clipping orchestrator
        try:
            params = {
                "video_id": video_id,
                "video_name_ext": f"{video_id}.{file_ext}",
                "priority": user_tier,
                "blob_container": BLOB_CONTAINER,
            }
            response = requests.get(f"{ORCHESTRATOR_APP_URL}/submit_auto_clipping", params=params, timeout=30)
            if response.status_code == 200:
                logger.info(f"[Submitted auto clipping task] - upload_id: {upload_id}, video_id: {video_id}")
            else:
                logger.error(f"[Orchestrator error] - upload_id: {upload_id}, response: {response.text}")
                with Session(engine) as cleanup_db:
                    _cleanup_video_by_id(cleanup_db, video_db_id)
                await upload_progress_manager.emit_upload_error(upload_id, "Failed to start auto clipping")
                return
        except requests.exceptions.RequestException as e:
            logger.error(f"[Orchestrator connection error] - upload_id: {upload_id}, error: {str(e)}")
            with Session(engine) as cleanup_db:
                _cleanup_video_by_id(cleanup_db, video_db_id)
            await upload_progress_manager.emit_upload_error(upload_id, "Failed to connect to processing server")
            return

        video_info = {
            "id": video_db_id,
            "game_id": video_id,
            "title": video_title,
            "video_duration": video_duration,
            "video_data_to_load": get_auto_clipping_data_to_load(),
        }
        await upload_progress_manager.emit_upload_complete(upload_id, video_id, video_info)

    except Exception as e:
        logger.error(f"[Auto clipping URL error] - upload_id: {upload_id}, error: {str(e)}")
        await upload_progress_manager.emit_upload_error(upload_id, str(e))
    finally:
        download_complete.set()
        try:
            await asyncio.wait_for(emitter_task, timeout=2.0)
        except (asyncio.TimeoutError, Exception):
            emitter_task.cancel()


def _cleanup_video_by_id(session: Session, video_db_id: int) -> None:
    try:
        video = session.get(Video, video_db_id)
        if video:
            session.delete(video)
            session.commit()
            logger.info(f"[Cleanup] Deleted video record id={video_db_id}")
    except Exception as e:
        logger.error(f"[Cleanup error] Failed to delete video id={video_db_id}: {e}")


def _cleanup_video(session: SessionDep, video_db_id: int) -> None:
    try:
        video = session.get(Video, video_db_id)
        if video:
            session.delete(video)
            session.commit()
            logger.info(f"[Cleanup] Deleted video record id={video_db_id}")
    except Exception as e:
        logger.error(f"[Cleanup error] Failed to delete video id={video_db_id}: {e}")
