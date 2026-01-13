import json
import uuid
import asyncio
import secrets
import string
import time
from datetime import datetime
from typing import Any, Optional, List

from loguru import logger
import requests
from fastapi import APIRouter, File, HTTPException, UploadFile, Form, BackgroundTasks
from sqlmodel import select, Session
from pydantic import BaseModel

from app.api.deps import CurrentUser, SessionDep
from app.api.routes.videos import create_video, update_video
from app.api.routes.audios import create_audio
from app.api.routes.users import register_user
from app.api.utils.upload_utils import (
    generate_video_id,
    get_video_data_to_load,
    get_video_processing_status,
    get_source_video_data_to_load,
    get_source_video_processing_status
)
from app.tools.azure import upload_file_to_blob_storage, upload_audio_to_blob_storage, get_audio_content_type, generate_upload_sas_url, smart_upload_from_url
from app.tools.queue_service import get_queue_service, QueueType
from app.tools.url_detector import detect_platform, CloudPlatform
from app.tools.cloud_downloaders import YouTubeDownloader, YouTubeAuthenticatedDownloader, GoogleDriveDownloader, DropboxDownloader
from app.models import Video, VideoCreate, UploadPublic, UploadBase, VideoUpdate, UserRegister, ProcessingStatus, AudioCreate, VideoType
from app.utils import (
    download_video_from_url, 
    generate_temp_password_email, 
    generate_upload_complete_email,
    send_email
)
from app.core.config import settings
from app.core.db import engine
from app import crud
from app.socket_manager import upload_progress_manager

router = APIRouter()
    
# ip addr show docker0  
ENVIRONMENT = settings.ENVIRONMENT
# ORCHESTRATOR_APP_URL = settings.ORCHESTRATOR_APP_URL
ORCHESTRATOR_APP_URL = "http://172.17.0.1:5000" if ENVIRONMENT == "local" else settings.ORCHESTRATOR_APP_URL
# BLOB_CONTAINER = "video-data-dev" if ENVIRONMENT in ("local", "staging") else "video-data"
BLOB_CONTAINER = settings.AZURE_STORAGE_CONTAINER_NAME

class VideoClip(BaseModel):
    start_time: float
    end_time: float
    name: str
    tags: List[str]
    
class VideoClipsData(BaseModel):
    clips: List[VideoClip]
    count: int
    has_trimming: bool

# New models for SAS-based upload
class UploadInitRequest(BaseModel):
    file_name: str
    file_ext: str
    project_id: Optional[str] = None
    upload_batch_id: Optional[str] = None

class UploadInitResponse(BaseModel):
    video_id: str
    sas_url: str
    blob_path: str
    status: str
    # Block upload configuration for faster parallel uploads
    block_size_mb: int = 4  # Recommended block size in MB
    max_concurrency: int = 8  # Recommended parallel upload threads

class UploadCompleteRequest(BaseModel):
    video_id: str
    file_name: str  # Original filename (without extension)
    file_ext: str
    project_id: Optional[str] = None
    sports_type: str
    skip_processing: bool = False
    video_clips_data: Optional[str] = None
    target_user_email: Optional[str] = None
    original_video_duration: Optional[float] = None
    upload_batch_id: Optional[str] = None

class UploadUrlRequest(BaseModel):
    url: str
    project_id: Optional[str] = None
    sports_type: str
    skip_processing: bool = False
    target_user_email: Optional[str] = None
    video_duration: Optional[float] = None  # Duration in seconds from frontend metadata extraction
    upload_batch_id: Optional[str] = None
    upload_id: Optional[str] = None  # Client-generated ID for socket progress tracking


class UploadUrlAsyncResponse(BaseModel):
    upload_id: str
    status: str  # "started" | "error"
    message: Optional[str] = None
    platform: Optional[str] = None  # Detected platform for client visibility


class UrlUploadError(Exception):
    """Custom exception for URL upload errors."""
    def __init__(self, message: str, error_type: str = "unknown"):
        self.message = message
        self.error_type = error_type
        super().__init__(self.message)

def create_new_user_from_email(target_user_email: str, session: SessionDep) -> CurrentUser:
    target_user = crud.get_user_by_email(
        session=session, 
        email=target_user_email
    )
    
    password = None  
    
    if not target_user:
        # Create new user using register_user function
        password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12))
        user_register = UserRegister(
            email=target_user_email,
            password=password,
            full_name=target_user_email
        )
        _ = register_user(session=session, user_in=user_register)
        target_user = crud.get_user_by_email(
            session=session, 
            email=target_user_email
        )
    
        # After creating the new user
        if settings.emails_enabled and password:
            temp_password_email = generate_temp_password_email(
                email_to=target_user_email,
                username=target_user_email,  # or target_user.full_name if available
                temp_password=password,
                login_link="https://creator.athleo.ai"
            )
            send_email(
                email_to=target_user_email,
                subject=temp_password_email.subject,
                html_content=temp_password_email.html_content,
            )
    
    return target_user

@router.post("/videos/upload/init", response_model=UploadInitResponse)
def init_video_upload(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: UploadInitRequest,
) -> Any:
    """
    Initialize a video upload and generate a SAS URL for direct client upload to Azure Blob Storage.
    
    Returns:
    - video_id: Unique identifier for this video
    - sas_url: Time-limited URL for direct upload to Azure Blob Storage
    - blob_path: The blob path where the video will be stored
    """
    video_id = generate_video_id()
    
    # Generate blob path: {video_id}/{video_id}.{ext}
    blob_path = f"{video_id}/{video_id}.{request_data.file_ext}"
    
    # Generate SAS URL with write permissions (60 minute expiry)
    try:
        sas_url = generate_upload_sas_url(
            blob_path=blob_path,
            container_name=BLOB_CONTAINER,
            expiry_minutes=60,
            content_type="video/mp4"
        )
        logger.info(f"[Generated SAS URL for upload] - video_id: {video_id}")
    except Exception as e:
        logger.error(f"[Error generating SAS URL] - {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={
                "status": "error",
                "data": {"message": "Failed to generate upload URL"}
            }
        )
    
    return UploadInitResponse(
        video_id=video_id,
        sas_url=sas_url,
        blob_path=blob_path,
        status="success",
        block_size_mb=4,  # 4MB blocks recommended for videos
        max_concurrency=8  # 8 parallel uploads for optimal speed
    )

@router.post("/videos/upload/complete", response_model=UploadPublic)
async def complete_video_upload(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: UploadCompleteRequest,
) -> Any:
    """
    Complete the video upload after client has uploaded to Azure Blob Storage.
    Creates database records and triggers video encoding/processing.
    
    Supports trimming: if video_clips_data contains clips, creates multiple video records
    and submits a single encode task that will process all clips.
    """
    logger.info(f"[Complete upload request received] - video_id: {request_data.video_id}")
    
    # Handle target user email if provided
    if request_data.target_user_email:
        current_user = create_new_user_from_email(request_data.target_user_email, session)
    
    # Parse clip data if provided
    clips = []
    has_trimming = False
    video_count = 1
    
    if request_data.video_clips_data:
        try:
            video_clips_parsed = json.loads(request_data.video_clips_data)
            clips = video_clips_parsed.get("clips", [])
            clip_count = video_clips_parsed.get("count", 0)
            has_trimming = video_clips_parsed.get("hasTrimming", False)
            video_count = 1 if not has_trimming and clip_count == 0 else clip_count
        except json.JSONDecodeError as e:
            logger.error(f"[Error parsing video_clips_data] - {str(e)}")
            raise HTTPException(
                status_code=400,
                detail={
                    "status": "error",
                    "data": {"message": "Invalid video clips data format"}
                }
            )
    
    # Prepare data for encoding task
    video_infos = []
    clip_encode_data = []  # For worker: [{video_id, start_time, end_time, name, tags}, ...]
    source_video_db_id = None  # Track source video DB ID for parent relationship
    
    # If trimming mode, first check if SOURCE video record exists, otherwise create it
    if has_trimming and clips:
        # Check if SOURCE video with this game_id already exists
        statement = select(Video).where(
            Video.game_id == request_data.video_id,
            Video.video_type == VideoType.SOURCE
        )
        existing_source_video = session.exec(statement).first()
        
        if existing_source_video:
            # Use existing SOURCE video record
            source_video_db_id = existing_source_video.id
            logger.info(f"[Using existing SOURCE video record] - video_id: {request_data.video_id}, db_id: {source_video_db_id}")
        else:
            # Create new SOURCE video record
            source_video_in = VideoCreate(
                title=request_data.file_name.split('.')[0],
                video_name_extension=request_data.file_ext,
                game_id=request_data.video_id,  # Source uses the blob video_id
                user_id=current_user.id,
                video_upload_dt=datetime.now(),
                video_type=VideoType.SOURCE,  # Mark as SOURCE using enum
                sport_type=request_data.sports_type,  # Sport type
                tags=[],
                # Metadata fields - will be populated by encode worker (though source won't be encoded)
                video_start_frame=None,
                video_max_frame=None,
                video_fps=None,
                video_duration=request_data.original_video_duration,
                video_width=None,
                video_height=None,
                video_player_meta=[],
                video_processing_status=get_source_video_processing_status(),
                video_data_to_load=get_source_video_data_to_load(),
                upload_group_id=request_data.upload_batch_id
            )
            source_video_create = create_video(
                session=session,
                current_user=current_user,
                video_in=source_video_in
            )
            source_video_db_id = source_video_create.id
            logger.info(f"[Created SOURCE video record] - video_id: {request_data.video_id}, db_id: {source_video_db_id}")
    
    for i in range(video_count):
        if has_trimming and clips:
            # Trimming mode: generate NEW video_id for each clip
            clip_video_id = generate_video_id()
            clip = clips[i]
            video_name = clip.get("name", f"Clip-{i+1}")
            video_tags = clip.get("tags", [])
            video_trim_start = clip.get("startTime", -1.0)
            video_trim_end = clip.get("endTime", -1.0)
            skip_processing = clip.get("skipProcessing", False)
            
            # Add to encode data for worker
            clip_encode_data.append({
                "video_id": clip_video_id,
                "start_time": video_trim_start,
                "end_time": video_trim_end,
                "name": video_name,
                "tags": video_tags,
                "skip_processing": skip_processing  # Per-clip skip_processing flag
            })
        else:
            # Single video mode: use the video_id from init (already uploaded to this location)
            clip_video_id = request_data.video_id
            video_name = request_data.file_name  # Use original filename
            video_tags = []
            video_trim_start = -1.0
            video_trim_end = -1.0
            # Use the overall skip_processing flag for the single video
            skip_processing = request_data.skip_processing
            # Determine video type based on duration: > 1 min = SOURCE, otherwise CLIP
            if request_data.original_video_duration and request_data.original_video_duration > 60:
                single_video_type = VideoType.SOURCE
            else:
                single_video_type = VideoType.CLIP
        
        # Prepare video_data_to_load and processing status
        # For trimming mode: always use clip settings (with skip_processing flag)
        # For single video mode: use source or clip settings based on video type
        if has_trimming:
            # Trimming mode: clips use standard processing status
            video_data_to_load = get_video_data_to_load(skip_processing)
            video_processing_status_dict = get_video_processing_status(skip_processing)
        elif single_video_type == VideoType.SOURCE:
            # Single SOURCE video: use source video settings (no AI processing)
            video_data_to_load = get_source_video_data_to_load()
            video_processing_status_dict = get_source_video_processing_status()
        else:
            # Single CLIP video: use standard clip settings
            video_data_to_load = get_video_data_to_load(skip_processing)
            video_processing_status_dict = get_video_processing_status(skip_processing)
        
        # Create video record in database
        # For trimming mode: clips are always CLIPs (with a SOURCE parent)
        # For single video mode: type based on duration (> 1 min = SOURCE, otherwise CLIP)
        video_in = VideoCreate(
            title=video_name,
            video_name_extension=request_data.file_ext,
            game_id=clip_video_id,
            user_id=current_user.id,
            video_upload_dt=datetime.now(),
            project_id=request_data.project_id,
            video_type=VideoType.CLIP if has_trimming else single_video_type,
            sport_type=request_data.sports_type,  # Sport type
            tags=video_tags,
            parent_video_id=source_video_db_id if has_trimming else None,  # Link to source if trimming
            # Metadata fields - will be populated by encode worker
            video_start_frame=None,
            video_max_frame=None,
            video_fps=None,
            # In single video mode, use the duration from frontend; in trimming mode, let encode worker calculate
            video_duration=request_data.original_video_duration if not has_trimming else None,
            video_width=None,
            video_height=None,
            video_player_meta=[],
            video_processing_status=video_processing_status_dict,
            video_data_to_load=video_data_to_load,
            upload_group_id=request_data.upload_batch_id
        )
        video_create = create_video(
            session=session,
            current_user=current_user,
            video_in=video_in
        )
        
        video_database_id = video_create.id
        logger.info(f"[Created video record] - video_id: {clip_video_id}, db_id: {video_database_id}")
        
        # Build response video_info
        video_info = {
            "id": video_database_id,
            "game_id": clip_video_id,
            "title": video_name,
            "video_start_frame": None,
            "video_max_frame": None,
            "video_fps": None,
            "video_duration": request_data.original_video_duration if not has_trimming else None,
            "video_width": None,
            "video_height": None,
            "video_player_meta": [],
            "video_data_to_load": video_data_to_load
        }
        video_infos.append(video_info)
    
    # Submit encode task to orchestrator
    # For trimming: submit ONE task with source blob + all clip info
    # For single video: submit task with just the video_id
    try:
        if has_trimming and clips:
            # Trimming mode: pass source blob path and clip data to worker
            pre_check_url = f'{ORCHESTRATOR_APP_URL}/pre_check'
            params = {
                'video_id': request_data.video_id,  # Source video_id for blob lookup
                'video_name_ext': f"{request_data.video_id}.{request_data.file_ext}",
                'priority': current_user.tier,
                'blob_container': BLOB_CONTAINER,
                'clips': json.dumps(clip_encode_data),  # Pass clips data to worker (each clip has its own skip_processing)
                'sports_type': request_data.sports_type,
                'skip_processing': '1'  # Source video never needs AI processing; per-clip skip_processing is in clips data
            }
        else:
            # Single video mode
            clip_video_id = video_infos[0]["game_id"]
            pre_check_url = f'{ORCHESTRATOR_APP_URL}/pre_check'
            params = {
                'video_id': clip_video_id,
                'video_name_ext': f"{clip_video_id}.{request_data.file_ext}",
                'priority': current_user.tier,
                'blob_container': BLOB_CONTAINER,
                'video_trim_start': -1.0,
                'video_trim_end': -1.0,
                'sports_type': request_data.sports_type,
                'skip_processing': '1' if request_data.skip_processing else '0',
                'video_type': single_video_type.value  # Pass video type to worker (source or clip)
            }
        
        pre_check_response = requests.get(pre_check_url, params=params)
        if pre_check_response.status_code != 200:
            logger.error(f"[Error submitting encode task] - {pre_check_response.text}")
            raise HTTPException(
                status_code=pre_check_response.status_code,
                detail={
                    "status": "error",
                    "data": {"message": "Failed to start video encoding"}
                }
            )
        
        logger.info(f"[Submitted encode task] - video_id: {request_data.video_id}")
        
        # Worker will handle AI processing submission directly after encoding
        # No need for background polling task
        
    except requests.exceptions.RequestException as e:
        logger.error(f"[Error connecting to orchestrator] - {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={
                "status": "error",
                "data": {"message": "Failed to connect to processing server"}
            }
        )
    
    return UploadPublic(data=video_infos, status="success")

@router.post("/videos/upload/url", response_model=UploadUrlAsyncResponse)
async def upload_video_from_url(
    background_tasks: BackgroundTasks,
    *,
    session: SessionDep,
    current_user: CurrentUser,
    request_data: UploadUrlRequest,
) -> Any:
    """
    Upload a video from a URL with real-time progress via Socket.IO.
    
    Supports:
    - Direct video URLs (mp4, webm, etc.)
    - YouTube URLs
    - Google Drive URLs
    - Dropbox URLs
    
    Flow:
    1. Frontend generates upload_id and subscribes to socket room: emit('join-upload', {upload_id})
    2. Frontend calls this endpoint with the upload_id
    3. Endpoint validates URL and returns immediately with status "started"
    4. Backend processes upload in background, emitting progress via socket:
       - 'upload-started': {upload_id, filename, total_bytes}
       - 'upload-progress': {upload_id, bytes_uploaded, total_bytes, percentage}
       - 'upload-complete': {upload_id, video_id, video_info}
       - 'upload-error': {upload_id, error}
    """
    upload_id = request_data.upload_id or str(uuid.uuid4())
    
    # Detect platform early for fail-fast validation
    detection = detect_platform(request_data.url)
    
    logger.info(
        f"[URL upload initiated] - "
        f"upload_id: {upload_id}, "
        f"platform: {detection.platform.value}, "
        f"user_id: {current_user.id}"
    )
    
    # Validate platform - reject unsupported URLs before starting background task
    if detection.platform == CloudPlatform.UNSUPPORTED:
        logger.warning(f"[URL upload rejected] - upload_id: {upload_id}, reason: unsupported URL")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "message": "Unsupported URL: could not detect video source"
            }
        )
    
    # Handle target user - create if needed, before background task
    actual_user = current_user
    if request_data.target_user_email:
        actual_user = create_new_user_from_email(request_data.target_user_email, session)
    
    # Start background task with pre-detected platform info
    background_tasks.add_task(
        process_url_upload_with_progress,
        upload_id=upload_id,
        url=request_data.url,
        platform=detection.platform,
        video_id_hint=detection.video_id,
        direct_download_url=detection.direct_download_url,
        project_id=request_data.project_id,
        sports_type=request_data.sports_type,
        skip_processing=request_data.skip_processing,
        video_duration=request_data.video_duration,
        upload_batch_id=request_data.upload_batch_id,
        user_id=actual_user.id,
        user_tier=actual_user.tier
    )
    
    return UploadUrlAsyncResponse(
        upload_id=upload_id,
        status="started",
        message="Upload started. Listen to socket events for progress.",
        platform=detection.platform.value
    )


async def process_url_upload_with_progress(
    upload_id: str,
    url: str,
    platform: CloudPlatform,
    video_id_hint: Optional[str],
    direct_download_url: Optional[str],
    project_id: Optional[str],
    sports_type: str,
    skip_processing: bool,
    video_duration: Optional[float],
    upload_batch_id: Optional[str],
    user_id: int,
    user_tier: int
):
    """
    Background task to process URL upload with socket progress updates.
    
    Handles:
    - Direct video URLs
    - Cloud platform downloads (YouTube, Google Drive, Dropbox)
    - Progress emission via WebSocket
    - Video record creation
    - Encoding task submission
    - Error handling with appropriate socket events
    """
    from app.models import User
    
    video_id = generate_video_id()
    file_ext = 'mp4'  # Placeholder - will be updated after download with real extension
    blob_path_prefix = f"{video_id}/{video_id}"  # Extension added after we know the real format
    loop = asyncio.get_event_loop()
    
    try:
        # Progress callback - emits socket events from sync context
        def on_progress(bytes_uploaded: int, total_bytes: int, percentage: float):
            asyncio.run_coroutine_threadsafe(
                upload_progress_manager.emit_upload_progress(upload_id, bytes_uploaded, total_bytes, percentage),
                loop
            )
        
        # Emit upload started
        platform_name = platform.value.replace('_', ' ').title()
        await upload_progress_manager.emit_upload_started(upload_id, f"{platform_name} video", 0)
        
        upload_result = None
        video_title = None
        download_result = None  # Will hold DownloadResult for cloud platforms
        
        if platform == CloudPlatform.YOUTUBE:
            with Session(engine) as db:
                downloader = YouTubeAuthenticatedDownloader()
                
                # Use authenticated download with license and ownership checks
                download_result = await downloader.download_with_auth(
                    video_id=video_id_hint,
                    blob_path_prefix=blob_path_prefix,
                    container_name=BLOB_CONTAINER,
                    user_id=user_id,
                    session=db,
                    progress_callback=on_progress
                )
                
                if download_result.success:
                    upload_result = {
                        'success': True,
                        'filename': download_result.filename,
                        'size_bytes': download_result.size_bytes
                    }
                    video_title = download_result.title
                    video_duration = download_result.duration_seconds
                    file_ext = download_result.file_extension or 'mp4'
                    logger.info(f"[YouTube download authorized] - license: {download_result.license_type}, ownership_verified: {download_result.ownership_verified}")
                elif download_result.fallback:
                    # Bot detection - provide YouTube Studio fallback
                    fallback = download_result.fallback
                    error_msg = f"YOUTUBE_STUDIO_FALLBACK:{fallback.studio_url}:{fallback.title}:{fallback.reason}"
                    upload_result = {'success': False, 'error': error_msg}
                    logger.info(f"[YouTube download fallback] - studio_url: {fallback.studio_url}")
                else:
                    # Authorization failed (not owner, not CC, etc.)
                    upload_result = {'success': False, 'error': download_result.error}
                    logger.info(f"[YouTube download denied] - reason: {download_result.error}")
        elif platform == CloudPlatform.GOOGLE_DRIVE:
            # Use Google Drive downloader
            if not video_id_hint:
                raise UrlUploadError("Could not extract Google Drive file ID", "invalid_url")
            
            logger.info(f"[Google Drive download] - upload_id: {upload_id}, file_id: {video_id_hint}")
            downloader = GoogleDriveDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    file_id=video_id_hint,
                    blob_path_prefix=blob_path_prefix,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress
                )
            )
            if download_result.success:
                upload_result = {
                    'success': True,
                    'filename': download_result.filename,
                    'size_bytes': download_result.size_bytes
                }
                video_title = download_result.title
                file_ext = download_result.file_extension or 'mp4'
            else:
                upload_result = {'success': False, 'error': download_result.error}
                
        elif platform == CloudPlatform.DROPBOX:
            # Use Dropbox downloader
            logger.info(f"[Dropbox download] - upload_id: {upload_id}")
            download_url = direct_download_url or url
            downloader = DropboxDownloader()
            download_result = await loop.run_in_executor(
                None,
                lambda: downloader.download_to_blob(
                    url=download_url,
                    blob_path_prefix=blob_path_prefix,
                    container_name=BLOB_CONTAINER,
                    progress_callback=on_progress
                )
            )
            if download_result.success:
                upload_result = {
                    'success': True,
                    'filename': download_result.filename,
                    'size_bytes': download_result.size_bytes
                }
                video_title = download_result.title
                file_ext = download_result.file_extension or 'mp4'
            else:
                upload_result = {'success': False, 'error': download_result.error}
        else:
            # Direct URL - use existing smart_upload_from_url (uses mp4 extension)
            logger.info(f"[Direct URL upload] - upload_id: {upload_id}")
            blob_path = f"{blob_path_prefix}.{file_ext}"  # Direct URLs use placeholder extension
            upload_result = await loop.run_in_executor(
                None,
                lambda: smart_upload_from_url(
                    source_url=url,
                    blob_path=blob_path,
                    container_name=BLOB_CONTAINER,
                    content_type="video/mp4",
                    chunk_size=4 * 1024 * 1024,
                    max_size_bytes=300 * 1024 * 1024,
                    progress_callback=on_progress
                )
            )
        
        # Check upload result
        if not upload_result['success']:
            logger.error(
                f"[URL upload failed] - "
                f"upload_id: {upload_id}, "
                f"platform: {platform.value}, "
                f"error: {upload_result.get('error')}"
            )
            await upload_progress_manager.emit_upload_error(upload_id, upload_result.get('error', 'Upload failed'))
            return
        
        # Extract filename and extension from result (for direct URLs only - cloud platforms set file_ext above)
        video_filename = upload_result.get('filename', f"Video-{video_id}")
        if platform == CloudPlatform.DIRECT and '.' in video_filename:
            # For direct URLs, try to extract extension from the downloaded filename
            file_ext = video_filename.split('.')[-1].lower()
        # Use video_title from cloud downloader if available, otherwise extract from filename
        if not video_title:
            video_title = video_filename.rsplit('.', 1)[0] if '.' in video_filename else video_filename
        
        logger.info(
            f"[URL upload to blob complete] - "
            f"upload_id: {upload_id}, "
            f"video_id: {video_id}, "
            f"platform: {platform.value}"
        )
        
        # Determine video type and processing status
        video_type = VideoType.CLIP if (video_duration and video_duration <= 60) else VideoType.SOURCE
        
        if video_type == VideoType.SOURCE:
            video_data_to_load = get_source_video_data_to_load()
            processing_status = get_source_video_processing_status()
        else:
            video_data_to_load = get_video_data_to_load(skip_processing)
            processing_status = get_video_processing_status(skip_processing)
        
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
        
        # Submit encode task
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
                logger.info(f"[Submitted encode task] - upload_id: {upload_id}, video_id: {video_id}")
            else:
                logger.error(f"[Error submitting encode task] - upload_id: {upload_id}, response: {response.text}")
        except requests.exceptions.RequestException as e:
            logger.error(f"[Error connecting to orchestrator] - upload_id: {upload_id}, error: {str(e)}")
        
        # Emit completion
        video_info = {
            "id": video_db_id,
            "game_id": video_id,
            "title": video_title,
            "video_duration": video_duration,
            "video_data_to_load": video_data_to_load,
            "platform": platform.value
        }
        await upload_progress_manager.emit_upload_complete(upload_id, video_id, video_info)
        
        logger.info(
            f"[URL upload complete] - "
            f"upload_id: {upload_id}, "
            f"video_id: {video_id}, "
            f"platform: {platform.value}"
        )
    
    except asyncio.TimeoutError:
        logger.error(
            f"[URL upload timeout] - "
            f"upload_id: {upload_id}, "
            f"platform: {platform.value}"
        )
        await upload_progress_manager.emit_upload_error(
            upload_id,
            "Download timed out. Please try again or use a smaller file."
        )
    
    except UrlUploadError as e:
        logger.error(
            f"[URL upload error] - "
            f"upload_id: {upload_id}, "
            f"error_type: {e.error_type}, "
            f"message: {e.message}"
        )
        await upload_progress_manager.emit_upload_error(upload_id, e.message)
        
    except Exception as e:
        logger.error(
            f"[URL upload unexpected error] - "
            f"upload_id: {upload_id}, "
            f"error: {str(e)}"
        )
        # Don't expose internal error details to client
        await upload_progress_manager.emit_upload_error(upload_id, "An unexpected error occurred during upload")

    
@router.post("/videos/upload", response_model=UploadPublic)
async def upload_video(
    background_tasks: BackgroundTasks,
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: Optional[str] = Form(None),
    sports_type: str = Form(...),
    debug: int = Form(0),
    video_clips_data: Optional[str] = Form(None),
    video_trim_start: float = Form(-1.0),
    video_trim_end: float = Form(-1.0),
    skip_processing: bool = Form(False),
    url: Optional[str] = Form(None),
    video_file: Optional[UploadFile] = File(None),
    target_user_email: Optional[str] = Form(None),
) -> Any:
    """
    DEPRECATED: Legacy upload endpoint - use /videos/upload/init + /complete for file uploads
    or /videos/upload/url for URL uploads.
    
    This endpoint is maintained for backward compatibility only.
    """
    logger.warning("[DEPRECATED] /videos/upload endpoint called - please migrate to new SAS-based upload flow")
    
    if debug:
        # Return fake video meta for debug mode
        video_infos = []
        for i in range(video_count):
            video_id = generate_video_id()
            
            if video_clips_data and has_trimming:
                video_name = clips[i].get("name", f"testVideo-{i+1}")
            else:
                video_name = "testVideo"
            
            video_create = VideoCreate(
                title=video_name,
                game_id=video_id,
                user_id=current_user.id,
                video_upload_dt=datetime.now(),
                project_id=project_id
            )
            _ = create_video(
                session=session, 
                current_user=current_user, 
                video_in=video_create
            )
            video_meta = {
                'id': video_id,
                "name": "Branding",
                'version': '0',
                'start_frame': 0,
                'max_frame': 359,
                'fps': 60, 
                'duration': 5,
                'width': 1920,
                'height': 1080,
                'player_meta': [],
                "toLoad": [
                    {
                        "type": "video",
                        "required": True
                    },
                    {
                        "type": "data",
                        "required": False
                    },
                    {
                        "type": "mask",
                        "required": False
                    }
                ]
            }
            video_infos.append(video_meta)
            time.sleep(1)
        
        # Always return array format as per UploadPublic model definition
        return UploadPublic(data=video_infos, status="success")

    logger.info(f"[Received upload request]")        
            
    # check request content type
    if url:
        video_file, check = await download_video_from_url(url)  # Fixed: use url instead of upload_in.url
        logger.info(f"[Downloaded video from URL].")
        if check == -1:
            error_message = {
                "status": "error",
                "data": {
                    "message": "Failed to download video from URL"
                }
            }
            logger.error(f"[Error: Failed to download video from URL].")
            raise HTTPException(status_code=400, detail=error_message)
        elif check == -2:
            error_message = {
                "status": "error",
                "data": {
                    "message": "Invalid video format"
                }
            }
            logger.error(f"[Error: Invalid video format].")
            raise HTTPException(status_code=400, detail=error_message)
        elif check == -3:
            error_message = {
                "status": "error",
                "data": {
                    "message": "Video too large"
                }
            }
            logger.error(f"[Error: Video too large].")
            raise HTTPException(status_code=400, detail=error_message)
    if not video_file:
        error_message = {
            "status": "error",
            "data": {
                "message": "No video file provided"
            }
        }
        logger.error(f"[Error: No video file provided].")
        raise HTTPException(status_code=400, detail=error_message)
    
    if target_user_email:
        current_user = create_new_user_from_email(target_user_email, session)
    
    # Handle compatibility mode: support both old single video mode and new clips mode
    if video_clips_data:
        # New clips mode
        video_clips_parsed = json.loads(video_clips_data)
        clips = video_clips_parsed.get("clips", [])
        clip_count = video_clips_parsed.get("count", 0)
        has_trimming = video_clips_parsed.get("hasTrimming", False)
        video_count = 1 if not has_trimming and clip_count == 0 else clip_count
    else:
        # Old compatibility mode - single video with optional trim
        clips = []
        clip_count = 0
        has_trimming = video_trim_start != -1.0 or video_trim_end != -1.0
        video_count = 1
    
    # Read file content once to avoid file pointer issues
    file_ext = video_file.filename.split('.')[-1]
    video_file_content = video_file.file.read()
    
    video_infos = []
    
    for i in range(video_count):
        if video_clips_data and has_trimming:
            # New clips mode with trimming
            video_trim_start_current = clips[i].get("startTime", -1.0)
            video_trim_end_current = clips[i].get("endTime", -1.0)
            video_name = clips[i].get("name", f"{video_file.filename}-{i+1}")
            video_tags = clips[i].get("tags", [])
        elif video_clips_data:
            # New clips mode without trimming
            video_trim_start_current = -1.0
            video_trim_end_current = -1.0
            video_name = video_file.filename
            video_tags = []
        else:
            # Old compatibility mode
            video_trim_start_current = video_trim_start
            video_trim_end_current = video_trim_end
            video_name = video_file.filename
            video_tags = []
    
        # Convert form fields to UploadBase model
        upload_in = UploadBase(
            project_id=project_id,
            tier=current_user.tier,
            sports_type=sports_type,
            debug=debug,
            video_trim_start=video_trim_start_current,
            video_trim_end=video_trim_end_current,
            url=url,
            target_user_email=target_user_email
        )
    
        # upload video to blob storage
        try:
            video_id = generate_video_id()
            blob_folder_name = video_id
            # rename the video file to the video_id
            new_video_name_ext = f"{video_id}.{file_ext}"
            
            upload_file_to_blob_storage(video_file_content, blob_folder_name, new_video_name_ext, BLOB_CONTAINER)
            logger.info(f"[Uploaded video {new_video_name_ext} to blob storage {blob_folder_name}].")
        except Exception as e:
            error_message = {
                "status": "error",
                "data": {
                    "message": str(e)
                }
            }
            logger.error(f"[Error: Failed to upload video to blob storage].")
            raise HTTPException(status_code=500, detail=error_message)
    
        logger.info(f"[Submit pre-check task for {video_id}].")
        # send pre-check task to orchestrator app
        pre_check_url = f'{ORCHESTRATOR_APP_URL}/pre_check'
        params = {
            'video_id': video_id,
            'video_name_ext': new_video_name_ext,
            'priority': upload_in.tier,
            'blob_container': BLOB_CONTAINER,
            'video_trim_start': upload_in.video_trim_start,
            'video_trim_end': upload_in.video_trim_end,
            'sports_type': sports_type,
            'skip_processing': '1' if skip_processing else '0'
        }
        pre_check_response = requests.get(pre_check_url, params=params)
        if pre_check_response.status_code != 200:
            error_message = {
                "status": "error",
                "data": {
                    "message": f"Failed to check video metadata for {new_video_name_ext}."
                }
            }
            logger.error(f"Failed to check video metadata for {new_video_name_ext}.")
            raise HTTPException(status_code=pre_check_response.status_code, detail=error_message)
            
        # Prepare video_data_to_load for skip_processing mode
        if skip_processing:
            video_data_to_load = [
                {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "sprite", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value},
                {"type": "data", "required": False, "status": ProcessingStatus.SKIPPED.value},
                {"type": "mask", "required": False, "status": ProcessingStatus.SKIPPED.value}
            ]
            
            # Set appropriate status when AI processing is skipped
            video_processing_status_dict = {
                "encode_video": "starting",
                "tracking": "skipped",
                "detection": "skipped",
                "segmentation": "skipped",
                "data_post_processing": "skipped",
                "source_processing": "skipped",  # Not applicable for clip videos
                "overall": "Transcoding started (AI processing skipped)"
            }
        else:
            # Default video_data_to_load - will be updated during encode with actual metadata
            video_data_to_load = [
                {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "sprite", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value},
                {"type": "data", "required": False, "status": ProcessingStatus.PENDING.value},
                {"type": "mask", "required": False, "status": ProcessingStatus.PENDING.value}
            ]
            
            # Default status for full processing
            video_processing_status_dict = {
                "encode_video": "starting",
                "tracking": "pending",
                "detection": "pending",
                "segmentation": "pending",
                "data_post_processing": "pending",
                "overall": "Transcoding started"
            }
        
        # Create video in database WITHOUT metadata (will be populated during encode)
        video_in = VideoCreate(
            title=video_name,
            video_name_extension=file_ext,
            game_id=video_id,
            user_id=current_user.id,
            video_upload_dt=datetime.now(),
            project_id=upload_in.project_id,
            video_type=upload_in.sports_type,
            tags=video_tags,
            # Metadata fields - will be populated by encode worker
            video_start_frame=None,
            video_max_frame=None,
            video_fps=None,
            video_duration=None,
            video_width=None,
            video_height=None,
            video_player_meta=[],
            video_processing_status=video_processing_status_dict,
            video_data_to_load=video_data_to_load
        )
        video_create = create_video(
            session=session, 
            current_user=current_user, 
            video_in=video_in
        )
        
        video_database_id = video_create.id
        logger.info(f"[Added video {video_id} info to database].")
        
        # Build response video_info (metadata will be None until encode completes)
        video_info = {
            "id": video_database_id,
            "game_id": video_id,
            "title": video_name,
            "video_start_frame": None,
            "video_max_frame": None,
            "video_fps": None,
            "video_duration": None,
            "video_width": None,
            "video_height": None,
            "video_player_meta": [],
            "video_data_to_load": video_data_to_load
        }

        # Note: Old endpoint - worker will handle AI processing submission
        logger.info(f"[Submitted video processing task].")
        logger.info(f"[Finished upload request] - {video_id}.")
        
        video_infos.append(video_info)
        time.sleep(1)
    
    # Always return array format as per UploadPublic model definition
    return UploadPublic(data=video_infos, status="success")
    
@router.post("/audios/upload", response_model=UploadPublic)
async def upload_audio(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    audio_file: UploadFile = File(None),
    audio_duration: float = Form(...),
) -> Any:
    

    # Read audio file content
    audio_file_content = audio_file.file.read()
    audio_name = audio_file.filename
    audio_file_ext = audio_name.split('.')[-1]

    audio_content_type = get_audio_content_type(audio_file_ext)

        # Create audio record
    audio_in = AudioCreate(
        audio_duration=audio_duration,
        audio_type=audio_content_type,
        audio_title=audio_name,
        audio_upload_dt=datetime.now()
    )
    audio_create = create_audio(
        session=session,
        current_user=current_user,
        audio_in=audio_in
    )

    audio_id = audio_create.id
    
    try:
        upload_audio_to_blob_storage(
            audio_file=audio_file_content, 
            folder_name=audio_id, 
            audio_name=audio_name, 
            content_type=audio_content_type
        )
        logger.info(f"[Uploaded audio {audio_name} to blob storage {audio_id}].")
    except Exception as e:
        logger.error(f"[Error: Failed to upload audio to blob storage: {str(e)}].")
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": f"Failed to upload audio: {str(e)}"}}
        )



    # Convert audio to dict format for response
    audio_dict = audio_create.model_dump()
    audio_dict["audio_upload_dt"] = audio_create.audio_upload_dt.isoformat() if audio_create.audio_upload_dt else None

    return UploadPublic(data=[audio_dict], status="success")


@router.post("/videos/{id}/process", response_model=UploadPublic)
def apply_processing_to_video(
    id: int,
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """
    Apply AI processing to a video that was previously uploaded with skip_processing=True.
    This endpoint will:
    1. Update video status from skipped to pending for data and mask tasks
    2. Submit the processing task to the orchestrator
    """
    
    # Fetch the video by game_id
    statement = select(Video).where(Video.id == id)
    video = session.exec(statement).first()
    
    if not video:
        logger.error(f"[Error: Video not found - {id}]")
        raise HTTPException(
            status_code=404, 
            detail={
                "status": "error",
                "data": {"message": f"Video not found"}
            }
        )
    
    # Check if the video belongs to the current user (unless superuser)
    if not current_user.is_superuser and video.user_id != current_user.id:
        logger.error(f"[Error: Unauthorized access to video {id}]")
        raise HTTPException(
            status_code=403,
            detail={
                "status": "error",
                "data": {"message": "Not authorized to process this video"}
            }
        )
    
    # Check if video_data_to_load exists
    if not video.video_data_to_load:
        logger.error(f"[Error: Video data to load not found for {id}]")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "data": {"message": "Video processing configuration not found"}
            }
        )
    
    # Check if data and mask tasks were skipped (indicating this was uploaded with skip_processing)
    data_and_mask_tasks_skipped = all(
        task['status'] == ProcessingStatus.SKIPPED.value 
        for task in video.video_data_to_load 
        if task['type'] in ['data', 'mask']
    )
    
    if not data_and_mask_tasks_skipped:
        logger.error(f"[Error: No data and mask tasks skipped found for video {id}]")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "data": {"message": "This video does not have skipped processing tasks"}
            }
        )
    
    # Check if encoding is complete (required before AI processing)
    video_task = next((task for task in video.video_data_to_load if task['type'] == 'video'), None)
    if not video_task or video_task['status'] != ProcessingStatus.FINISHED.value:
        logger.error(f"[Error: Video encoding not complete for {id}]")
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "data": {"message": "Video encoding must be complete before applying AI processing"}
            }
        )
    
    # Update video_data_to_load: change SKIPPED to PENDING for data and mask
    updated_data_to_load = []
    for task in video.video_data_to_load:
        task_copy = task.copy()
        if task['type'] in ['data', 'mask'] and task['status'] == ProcessingStatus.SKIPPED.value:
            task_copy['status'] = ProcessingStatus.PENDING.value
        updated_data_to_load.append(task_copy)
    
    # Update video_processing_status: change skipped to pending
    status_dict = video.video_processing_status
    if isinstance(status_dict, dict):
        if status_dict.get('tracking') == 'skipped':
            status_dict['tracking'] = 'pending'
        if status_dict.get('detection') == 'skipped':
            status_dict['detection'] = 'pending'
        if status_dict.get('segmentation') == 'skipped':
            status_dict['segmentation'] = 'pending'
        if status_dict.get('data_post_processing') == 'skipped':
            status_dict['data_post_processing'] = 'pending'
        status_dict['overall'] = 'AI Processing started'
    
    # Update video in database
    video_update = VideoUpdate(
        video_data_to_load=updated_data_to_load,
        video_processing_status=status_dict
    )
    update_video(
        session=session,
        current_user=current_user,
        id=video.id,
        video_in=video_update
    )
    
    # Refresh the video object to get the latest data from database
    session.refresh(video)
    
    logger.info(f"[Updated video {id} to enable AI processing]")
    
    # Get required information for orchestrator submission
    sports_type = video.video_type or 'basketball'  # Default to basketball if not set
    user_tier = current_user.tier or 1
    video_name_ext = f"{video.game_id}.{video.video_name_extension}"
    
    # Set player limit based on sports type
    player_limit = {
        'basketball': 10,
        'soccer': 22,
        'volleyball': 12,
        'lacrosse': 20,
    }
    
    # Submit processing task to orchestrator
    processing_task_data = {
        "video_id": video.game_id,
        "video_name_ext": video_name_ext,
        "player_limit": player_limit.get(sports_type, 10),
        "priority": user_tier,
        "blob_container": BLOB_CONTAINER
    }
    
    headers = {'Content-Type': 'application/json'}
    
    try:
        submit_task_response = requests.post(
            f'{ORCHESTRATOR_APP_URL}/submit_task',
            data=json.dumps(processing_task_data),
            headers=headers,
            timeout=10
        )
        
        if submit_task_response.status_code != 200:
            logger.error(f"[Error: Failed to submit processing task for {id}]")
            raise HTTPException(
                status_code=500,
                detail={
                    "status": "error",
                    "data": {"message": "Failed to submit processing task to server"}
                }
            )
        
        logger.info(f"[Successfully submitted AI processing task for {id}]")
        
        # Construct video info response matching upload API format
        video_info = {
            "id": video.id,
            "game_id": video.game_id,
            "video_start_frame": video.video_start_frame,
            "video_max_frame": video.video_max_frame,
            "video_fps": video.video_fps,
            "video_duration": video.video_duration,
            "video_width": video.video_width,
            "video_height": video.video_height,
            "video_player_meta": video.video_player_meta,
            "video_data_to_load": video.video_data_to_load,
            "video_processing_status": video.video_processing_status
        }
        
        return UploadPublic(data=[video_info], status="success")
        
    except requests.exceptions.RequestException as e:
        logger.error(f"[Error: Failed to connect to server for {id}: {str(e)}]")
        raise HTTPException(
            status_code=500,
            detail={
                "status": "error",
                "data": {"message": f"Failed to connect to server: {str(e)}"}
            }
        )

@router.post("/send-upload-complete-email")
def send_upload_complete_email_api(
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """
    Trigger the upload complete email for the current authenticated user using current timestamp.
    """
    # Obtain information directly from current_user
    target_email = current_user.email
    username = current_user.full_name or current_user.email
    
    # Construction information
    editor_url = "https://creator.athleo.ai"
    
    email_data = generate_upload_complete_email(
        email_to=target_email,
        username=username,
        editor_url=editor_url,
    )
    
    send_email(
        email_to=target_email,
        subject=email_data.subject,
        html_content=email_data.html_content
    )
    
    return {"status": "success", "message": f"Email sent to {target_email}"}
