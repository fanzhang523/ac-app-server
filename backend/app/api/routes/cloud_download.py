"""
Cloud Video Download API Endpoint

Handles downloading videos from YouTube, Google Drive, and Dropbox URLs.
Follows the same pattern as /videos/upload/url with WebSocket progress tracking.
"""

import uuid
import asyncio
from datetime import datetime
from typing import Any, Optional

from loguru import logger
import requests
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

from app.api.deps import CurrentUser, SessionDep
from app.api.routes.videos import create_video
from app.api.routes.upload import create_new_user_from_email
from app.api.utils.upload_utils import (
    generate_video_id,
    get_video_data_to_load,
    get_video_processing_status,
    get_source_video_data_to_load,
    get_source_video_processing_status
)
from app.tools.url_detector import (
    CloudPlatform,
    detect_platform,
)
from app.tools.cloud_downloaders import (
    YouTubeDownloader,
    GoogleDriveDownloader,
    DropboxDownloader,
    DownloadResult,
)
from app.models import VideoCreate, VideoType
from app.core.config import settings
from app.core.db import engine
from app.socket_manager import upload_progress_manager

router = APIRouter()

ENVIRONMENT = settings.ENVIRONMENT
ORCHESTRATOR_APP_URL = "http://172.17.0.1:5000" if ENVIRONMENT == "local" else settings.ORCHESTRATOR_APP_URL
BLOB_CONTAINER = "video-data-dev" if ENVIRONMENT in ("local", "staging") else settings.AZURE_STORAGE_CONTAINER_NAME


# =============================================================================
# Request/Response Models
# =============================================================================

class CloudDownloadRequest(BaseModel):
    """Request model for cloud video download."""
    url: str
    project_id: Optional[str] = None
    sports_type: str
    skip_processing: bool = False
    upload_id: Optional[str] = None  # Client-generated ID for socket progress tracking
    video_duration: Optional[float] = None  # Duration hint from frontend
    upload_batch_id: Optional[str] = None
    target_user_email: Optional[str] = None


class CloudDownloadResponse(BaseModel):
    """Response model for cloud video download."""
    upload_id: str
    status: str  # "started" | "error"
    message: Optional[str] = None
    platform: Optional[str] = None


class CloudDownloadError(Exception):
    """Custom exception for cloud download errors."""
    def __init__(self, message: str, error_type: str = "unknown"):
        self.message = message
        self.error_type = error_type
        super().__init__(self.message)


# =============================================================================
# API Endpoint
# =============================================================================

@router.post("/videos/cloud/download", response_model=CloudDownloadResponse)
async def download_from_cloud(
    background_tasks: BackgroundTasks,
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: CloudDownloadRequest,
) -> Any:
    """
    Download a video from YouTube, Google Drive, or Dropbox.
    
    Flow:
    1. Frontend generates upload_id and subscribes to socket room: emit('join-upload', {upload_id})
    2. Frontend calls this endpoint with the upload_id
    3. Endpoint returns immediately with status "started"
    4. Backend processes download in background, emitting progress via socket:
       - 'upload-started': {upload_id, filename, total_bytes}
       - 'upload-progress': {upload_id, bytes_uploaded, total_bytes, percentage}
       - 'upload-complete': {upload_id, video_id, video_info}
       - 'upload-error': {upload_id, error}
    """
    upload_id = request_data.upload_id or str(uuid.uuid4())
    
    # Detect platform
    detection = detect_platform(request_data.url)
    
    logger.info(
        f"[Cloud download initiated] - "
        f"upload_id: {upload_id}, "
        f"platform: {detection.platform.value}, "
        f"user_id: {current_user.id}"
    )
    
    # Validate platform
    if detection.platform == CloudPlatform.UNSUPPORTED:
        logger.warning(f"[Cloud download rejected] - upload_id: {upload_id}, reason: unsupported URL")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "message": "Unsupported URL: platform not recognized"
            }
        )
    
    if detection.platform == CloudPlatform.DIRECT:
        logger.warning(f"[Cloud download rejected] - upload_id: {upload_id}, reason: direct URL (use /upload/url)")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "message": "Direct video URLs should use /videos/upload/url endpoint"
            }
        )
    
    # Handle target user - create if needed, before background task
    actual_user = current_user
    if request_data.target_user_email:
        actual_user = create_new_user_from_email(request_data.target_user_email, session)
    
    # Start background task
    background_tasks.add_task(
        process_cloud_download,
        upload_id=upload_id,
        url=request_data.url,
        platform=detection.platform,
        video_id_hint=detection.video_id,
        direct_download_url=detection.direct_download_url,
        project_id=request_data.project_id,
        sports_type=request_data.sports_type,
        skip_processing=request_data.skip_processing,
        video_duration_hint=request_data.video_duration,
        upload_batch_id=request_data.upload_batch_id,
        user_id=actual_user.id,
        user_tier=actual_user.tier
    )
    
    return CloudDownloadResponse(
        upload_id=upload_id,
        status="started",
        message="Download started. Listen to socket events for progress.",
        platform=detection.platform.value
    )


# =============================================================================
# Background Task
# =============================================================================

async def process_cloud_download(
    upload_id: str,
    url: str,
    platform: CloudPlatform,
    video_id_hint: Optional[str],
    direct_download_url: Optional[str],
    project_id: Optional[str],
    sports_type: str,
    skip_processing: bool,
    video_duration_hint: Optional[float],
    upload_batch_id: Optional[str],
    user_id: int,
    user_tier: int
):
    """
    Background task to process cloud download with socket progress updates.
    
    Handles:
    - Platform-specific download (YouTube, Google Drive, Dropbox)
    - Progress emission via WebSocket
    - Video record creation
    - Encoding task submission
    - Error handling with appropriate socket events
    """
    from app.models import User
    
    video_id = generate_video_id()
    file_ext = 'mp4'
    blob_path = f"{video_id}/{video_id}.{file_ext}"
    loop = asyncio.get_event_loop()
    
    start_time = datetime.now()
    
    try:
        # Progress callback - emits socket events from sync context
        def on_progress(bytes_downloaded: int, total_bytes: int, percentage: float):
            asyncio.run_coroutine_threadsafe(
                upload_progress_manager.emit_upload_progress(
                    upload_id, bytes_downloaded, total_bytes, percentage
                ),
                loop
            )
        
        # Emit upload started
        platform_name = platform.value.replace('_', ' ').title()
        await upload_progress_manager.emit_upload_started(
            upload_id, f"{platform_name} video", 0
        )
        
        logger.info(
            f"[Cloud download processing] - "
            f"upload_id: {upload_id}, "
            f"platform: {platform.value}, "
            f"video_id: {video_id}"
        )
        
        # Route to appropriate downloader
        download_result: DownloadResult
        
        if platform == CloudPlatform.YOUTUBE:
            downloader = YouTubeDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    url=url,
                    blob_path=blob_path,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress
                )
            )
            
        elif platform == CloudPlatform.GOOGLE_DRIVE:
            if not video_id_hint:
                raise CloudDownloadError("Could not extract Google Drive file ID", "invalid_url")
            
            downloader = GoogleDriveDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    file_id=video_id_hint,
                    blob_path=blob_path,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress
                )
            )
            
        elif platform == CloudPlatform.DROPBOX:
            download_url = direct_download_url or url
            downloader = DropboxDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    url=download_url,
                    blob_path=blob_path,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress
                )
            )
        else:
            raise CloudDownloadError(f"Unsupported platform: {platform.value}", "unsupported_platform")
        
        # Check download result
        if not download_result.success:
            logger.error(
                f"[Cloud download failed] - "
                f"upload_id: {upload_id}, "
                f"platform: {platform.value}, "
                f"error: {download_result.error}"
            )
            await upload_progress_manager.emit_upload_error(upload_id, download_result.error)
            return
        
        # Calculate duration
        duration = datetime.now() - start_time
        logger.info(
            f"[Cloud download to blob complete] - "
            f"upload_id: {upload_id}, "
            f"video_id: {video_id}, "
            f"platform: {platform.value}, "
            f"size_bytes: {download_result.size_bytes}, "
            f"duration_seconds: {duration.total_seconds():.1f}"
        )
        
        # Determine video type and processing status
        video_duration = download_result.duration_seconds or video_duration_hint
        video_type = VideoType.CLIP if (video_duration and video_duration <= 60) else VideoType.SOURCE
        
        if video_type == VideoType.SOURCE:
            video_data_to_load = get_source_video_data_to_load()
            processing_status = get_source_video_processing_status()
        else:
            video_data_to_load = get_video_data_to_load(skip_processing)
            processing_status = get_video_processing_status(skip_processing)
        
        # Extract video title
        video_title = download_result.title or download_result.filename or f"Video-{video_id}"
        if '.' in video_title:
            video_title = video_title.rsplit('.', 1)[0]
        
        # Create video record
        with Session(engine) as db:
            current_user = db.get(User, user_id)
            
            video_in = VideoCreate(
                title=video_title,
                video_name_extension=file_ext,
                game_id=video_id,
                user_id=user_id,
                video_upload_dt=datetime.now(),
                project_id=project_id if video_type == VideoType.CLIP else None,
                video_type=video_type,
                sport_type=sports_type,
                tags=[],
                video_duration=video_duration,
                video_processing_status=processing_status,
                video_data_to_load=video_data_to_load,
                upload_group_id=upload_batch_id
            )
            
            video_record = create_video(session=db, current_user=current_user, video_in=video_in)
            video_db_id = video_record.id
        
        logger.info(
            f"[Created video record] - "
            f"upload_id: {upload_id}, "
            f"video_id: {video_id}, "
            f"db_id: {video_db_id}, "
            f"video_type: {video_type.value}"
        )
        
        # Submit encode task to orchestrator
        try:
            params = {
                'video_id': video_id,
                'video_name_ext': f"{video_id}.{file_ext}",
                'priority': user_tier,
                'blob_container': BLOB_CONTAINER,
                'video_trim_start': -1.0,
                'video_trim_end': -1.0,
                'sports_type': sports_type,
                'skip_processing': '1' if video_type == VideoType.SOURCE or skip_processing else '0',
                'video_type': video_type.value
            }
            response = requests.get(f'{ORCHESTRATOR_APP_URL}/pre_check', params=params, timeout=30)
            if response.status_code == 200:
                logger.info(
                    f"[Submitted encode task] - "
                    f"upload_id: {upload_id}, "
                    f"video_id: {video_id}"
                )
            else:
                logger.error(
                    f"[Error submitting encode task] - "
                    f"upload_id: {upload_id}, "
                    f"response: {response.text}"
                )
        except requests.exceptions.RequestException as e:
            logger.error(
                f"[Error connecting to orchestrator] - "
                f"upload_id: {upload_id}, "
                f"error: {str(e)}"
            )
        
        # Emit completion
        video_info = {
            "id": video_db_id,
            "game_id": video_id,
            "title": video_title,
            "video_duration": video_duration,
            "video_data_to_load": video_data_to_load,
            "platform": platform.value,
            "size_bytes": download_result.size_bytes
        }
        await upload_progress_manager.emit_upload_complete(upload_id, video_id, video_info)
        
        logger.info(
            f"[Cloud download complete] - "
            f"upload_id: {upload_id}, "
            f"video_id: {video_id}, "
            f"platform: {platform.value}"
        )
        
    except asyncio.TimeoutError:
        logger.error(
            f"[Cloud download timeout] - "
            f"upload_id: {upload_id}, "
            f"platform: {platform.value}"
        )
        await upload_progress_manager.emit_upload_error(
            upload_id, 
            f"Download timed out after {settings.CLOUD_DOWNLOAD_TIMEOUT_SECONDS // 60} minutes"
        )
        
    except CloudDownloadError as e:
        logger.error(
            f"[Cloud download error] - "
            f"upload_id: {upload_id}, "
            f"error_type: {e.error_type}, "
            f"message: {e.message}"
        )
        await upload_progress_manager.emit_upload_error(upload_id, e.message)
        
    except Exception as e:
        logger.error(
            f"[Cloud download unexpected error] - "
            f"upload_id: {upload_id}, "
            f"error: {str(e)}"
        )
        await upload_progress_manager.emit_upload_error(upload_id, "An unexpected error occurred")
