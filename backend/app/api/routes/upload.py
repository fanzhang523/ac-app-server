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
from app.tools.azure import upload_file_to_blob_storage, upload_audio_to_blob_storage, get_audio_content_type
from app.tools.queue_service import get_queue_service, QueueType
from app.models import Video, VideoCreate, UploadPublic, UploadBase, VideoUpdate, UserRegister, ProcessingStatus, ProgressPublic, AudioCreate
from app.utils import download_video_from_url, generate_temp_password_email, send_email
from app.core.config import settings
from app.core.db import engine
from app import crud

router = APIRouter()
    
# ip addr show docker0  
# ENVIRONMENT = settings.ENVIRONMENT
ORCHESTRATOR_APP_URL = settings.ORCHESTRATOR_APP_URL
# ORCHESTRATOR_APP_URL = "http://172.17.0.1:5000" if ENVIRONMENT == "local" else settings.ORCHESTRATOR_APP_URL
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

def get_task_status_message(video: Video, task_key: str) -> str:
    """Safely extract task status message with backward compatibility"""
    if video.video_processing_status is None:
        return "Unknown status"
    
    # New dict format
    if isinstance(video.video_processing_status, dict):
        return video.video_processing_status.get(task_key, "Unknown status")
    
    # Old string format (backward compatibility during migration)
    if isinstance(video.video_processing_status, str):
        return video.video_processing_status.split("--")[0]
    
    return "Unknown status"
    
async def process_video_async(video_database_id: int, video_id: str, new_video_name_ext: str, tier: int, sports_type: str):
    logger.info(f"[Checking encode progress].")
    
    # Create a new session for the background task
    with Session(engine) as session:
        while True:
            # Access the video processing progress
            statement = select(Video).where(Video.id == video_database_id)
            video = session.exec(statement).one()
            session.refresh(video)
            
            # Find video task in video_data_to_load
            logger.info(f"[Video data to load: {video.video_data_to_load}].")
            video_task = next((task for task in video.video_data_to_load if task['type'] == 'video'), None)
            if not video_task:
                logger.error(f"[Error: Video task not found].")
                raise HTTPException(status_code=400, detail={
                    "status": "error",
                    "data": {"message": "Video task configuration not found"}
                })
            
            encode_status = video_task['status']  # Now we know the status exists
            logger.info(f"[Encode status: {encode_status}].")
            if encode_status == ProcessingStatus.ERROR.value:
                error_message = video_task.get('error', 'Unknown error during video encoding')
                logger.error(f"[Error: {error_message}].")
                raise HTTPException(status_code=400, detail={
                    "status": "error",
                    "data": {"message": error_message}
                })
            
            elif encode_status == ProcessingStatus.FINISHED.value:
                break
                
            await asyncio.sleep(3)
            
            # Clear SQLAlchemy session to ensure fresh data
            session.expire_all()
            
        
        player_limit = {
            'basketball': 10,
            'soccer': 22,
            'volleyball': 12,
            'lacrosse': 20,
        }

        # Submit processing task
        processing_task_data = {
            "video_id": video_id,
            "video_name_ext": new_video_name_ext,
            "player_limit": player_limit.get(sports_type, 10),
            "priority": tier,
            "blob_container": BLOB_CONTAINER
        }
        headers = {'Content-Type': 'application/json'}
        submit_task_response = requests.post(
            f'{ORCHESTRATOR_APP_URL}/submit_task',
            data=json.dumps(processing_task_data),
            headers=headers
        )
        if submit_task_response.status_code != 200:
            logger.error(f"[Error: Failed to submit processing task].")
    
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
    
    if debug:
        # Return fake video meta for debug mode
        date = datetime.now().strftime("%m%d%y")
        
        video_infos = []
        for i in range(video_count):
            video_id = f"{date}-{uuid.uuid4()}"
            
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
    
    date = datetime.now().strftime("%m%d%y")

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
            video_id = f"{date}-{uuid.uuid4()}"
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
            'video_trim_end': upload_in.video_trim_end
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
        
        video_info = pre_check_response.json().get("data")
        
        # Check for abnormal FPS after pre-check
        video_fps = video_info.get("video_fps")
        if video_fps and video_fps > 200:
            logger.error(f"[Error: Abnormal video frame rate detected - {video_fps} FPS for video {video_id}].")
            error_message = {
                "status": "error",
                "data": {
                    "message": f"Abnormal video frame rate detected: {video_fps}. Frame rate values above 200 are not supported."
                }
            }
            raise HTTPException(status_code=400, detail=error_message)
            
        # Prepare video_data_to_load for skip_processing mode
        video_data_to_load = None
        video_processing_status_dict = None
        
        if skip_processing:
            video_data_to_load = [
                {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "sprite", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
                {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value},
                {"type": "data", "required": False, "status": ProcessingStatus.SKIPPED.value},
                {"type": "mask", "required": False, "status": ProcessingStatus.SKIPPED.value}
            ]
            video_info["video_data_to_load"] = video_data_to_load
            
            # Set appropriate status when AI processing is skipped
            video_processing_status_dict = {
                "encode_video": "starting",
                "tracking": "skipped",
                "detection": "skipped",
                "segmentation": "skipped",
                "data_post_processing": "skipped",
                "overall": "Transcoding started (AI processing skipped)"
            }
        else:
            # Default status for full processing
            video_processing_status_dict = {
                "encode_video": "starting",
                "tracking": "pending",
                "detection": "pending",
                "segmentation": "pending",
                "data_post_processing": "pending",
                "overall": "Transcoding started"
            }
        
        # Create video in database with all information including pre-check metadata
        video_in = VideoCreate(
            title=video_name,
            video_name_extension=file_ext,
            game_id=video_id,
            user_id=current_user.id,
            video_upload_dt=datetime.now(),
            project_id=upload_in.project_id,
            video_type=upload_in.sports_type,
            tags=video_tags,
            video_start_frame=video_info.get("video_start_frame"),
            video_max_frame=video_info.get("video_max_frame"),
            video_fps=video_info.get("video_fps"),
            video_duration=video_info.get("video_duration"),
            video_width=video_info.get("video_width"),
            video_height=video_info.get("video_height"),
            video_player_meta=video_info.get("video_player_meta"),
            video_processing_status=video_processing_status_dict,
            video_data_to_load=video_info.get("video_data_to_load")
        )
        video_create = create_video(
            session=session, 
            current_user=current_user, 
            video_in=video_in
        )
        
        video_database_id = video_create.id
        # append video_create.id to video_meta
        video_info["id"] = video_database_id
        logger.info(f"[Added video {video_id} info to database].")

        if not skip_processing:
        # Add the background task
            background_tasks.add_task(
                process_video_async,
                video_database_id,
                video_id,
                new_video_name_ext,
                upload_in.tier,
                upload_in.sports_type
            )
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

    
@router.get("/videos/{id}/progress")
async def get_progress(
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    type: str
) -> ProgressPublic:
    """Get progress information for a video with improved error handling"""
    try:
        # Validate progress type
        valid_types = ["video", "data", "mask", "sprite", "webvtt", "thumbnail"]
        if type not in valid_types:
            logger.warning(f"Invalid progress type '{type}' requested for video {id}")
            raise HTTPException(
                status_code=400,
                detail={
                    "status": "error", 
                    "data": {
                        "message": f"Invalid progress type: {type}. Valid types: {', '.join(valid_types)}"
                    }
                }
            )
        
        # Get the video using the video_id
        try:
            video = session.exec(select(Video).where(Video.id == id)).one()
        except Exception as e:
            logger.error(f"Video {id} not found: {str(e)}")
            raise HTTPException(
                status_code=404,
                detail={"status": "error", "data": {"message": "Video not found"}}
            )
        
        # Check if user has access to this video
        if video.user_id != current_user.id and not current_user.is_superuser:
            logger.warning(f"User {current_user.id} attempted to access video {id} owned by {video.user_id}")
            raise HTTPException(
                status_code=403,
                detail={"status": "error", "data": {"message": "Access denied"}}
            )
        
        logger.debug(f"Getting {type} progress for video {id} (game_id: {video.game_id})")
        
        # Route to appropriate handler
        if type == "video":
            return await handle_video_progress(video)
        elif type == "data":
            return await handle_data_progress(video)
        elif type == "mask":
            return await handle_mask_progress(video)
        elif type == "sprite":
            return await handle_video_progress(video, asset_type="sprite")
        elif type == "webvtt":
            return await handle_video_progress(video, asset_type="webvtt")
        elif type == "thumbnail":
            return await handle_video_progress(video, asset_type="thumbnail")
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except Exception as e:
        logger.error(f"Unexpected error getting progress for video {id}, type {type}: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": "Internal server error"}}
        )

async def handle_video_progress(video: Video, asset_type: str = "video") -> ProgressPublic:
    """Handle video encoding progress with improved error handling"""
    try:
        queue_service = get_queue_service()
        
        progress_data = video.video_processing_progress or {
            "video": 0, "data": {"tracking": 0, "detection": 0}, "mask": 0
        }
        
        # Find video task in video_data_to_load
        video_task = next((task for task in video.video_data_to_load if task['type'] == 'video'), None)
        if not video_task:
            logger.warning(f"Video task not found for video {video.game_id}")
            return ProgressPublic(
                data={"message": "Video task configuration not found"},
                status="error"
            )

        status = video_task.get('status', 'pending')
        logger.debug(f"Video {video.game_id} status: {status}")
        
        if status == "pending":
            # Get queue position for encode_video task
            encode_task_id = queue_service.get_task_id('encode_video', video.game_id)
            
            if encode_task_id:
                position = queue_service.get_task_position('encode_video', encode_task_id)
                logger.debug(f"Video {video.game_id} queue position: {position}")
                return ProgressPublic(
                    data={"position": position if position != float('inf') else "unknown"},
                    status=status
                )
            else:
                logger.warning(f"No encode task ID found for video {video.game_id}")
                return ProgressPublic(
                    data={"position": "unknown", "message": "Task not found in queue"},
                    status=status
                )
        
        elif status == "ongoing":
            return ProgressPublic(
                data={
                    "type": asset_type,
                    "progress": max(0, min(1, progress_data['video'] / 100))
                },
                status=status
            )
            
        elif status == "finished":
            return ProgressPublic(
                data={"type": asset_type, "progress": 1.0},
                status=status
            )
        
        elif status == "error": # Error: #101: brief error message -- [error details to hide from user]
            error_message = get_task_status_message(video, "encode_video").split("--")[0]
            return ProgressPublic(
                data={"type": asset_type, "message": error_message},
                status=status
            )
        
        else:
            logger.warning(f"Unknown status '{status}' for video {video.game_id}")
            return ProgressPublic(
                data={"message": f"Unknown status: {status}"},
                status="error"
            )
            
    except Exception as e:
        logger.error(f"Error in handle_video_progress for video {video.game_id}: {e}")
        return ProgressPublic(
            data={"message": "Internal error getting video progress"},
            status="error"
        )

async def handle_data_progress(video: Video) -> ProgressPublic:
    """Handle tracking and detection progress with improved error handling"""
    try:
        queue_service = get_queue_service()
        
        progress_data = video.video_processing_progress or {
            "video": 0, "data": {"tracking": 0, "detection": 0}, "mask": 0
        }
        
        # Find data task in video_data_to_load
        data_task = next((task for task in video.video_data_to_load if task['type'] == 'data'), None)
        if not data_task:
            logger.warning(f"Data task not found for video {video.game_id}")
            return ProgressPublic(
                data={"message": "Data task configuration not found"},
                status="error"
            )

        status = data_task.get('status', 'pending')
        logger.debug(f"Data task for video {video.game_id} status: {status}")
        
        if status == "pending":
            # Get queue positions for tracking and detection tasks
            positions = {}
            
            tracking_task_id = queue_service.get_task_id('tracking', video.game_id)
            if tracking_task_id:
                positions['tracking'] = queue_service.get_task_position('tracking', tracking_task_id)
            
            detection_task_id = queue_service.get_task_id('detection', video.game_id)
            if detection_task_id:
                positions['detection'] = queue_service.get_task_position('detection', detection_task_id)
            
            # Return the minimum position (whichever is ahead in queue)
            min_position = float('inf')
            if positions.get('tracking') and positions['tracking'] != "unknown":
                min_position = min(min_position, positions['tracking'])
            if positions.get('detection') and positions['detection'] != "unknown":
                min_position = min(min_position, positions['detection'])
            
            return ProgressPublic(
                data={
                    "position": min_position if min_position != float('inf') else "unknown",
                    "tracking_position": positions.get('tracking', "unknown"),
                    "detection_position": positions.get('detection', "unknown")
                },
                status=status
            )
        
        elif status == "ongoing" or status == "merging":
            # Get tracking and detection progress
            tracking_progress = max(0, min(1, progress_data['data'].get('tracking', 0) / 100))
            detection_progress = max(0, min(1, progress_data['data'].get('detection', 0) / 100))
            
            # Data progress is average of tracking and detection
            data_progress = (tracking_progress + detection_progress) / 2
            
            return ProgressPublic(
                data={
                    'type': 'data',
                    'progress': data_progress,
                    'tracking_progress': tracking_progress,
                    'detection_progress': detection_progress
                },
                status=status
            )
            
        elif status == "finished":
            return ProgressPublic(
                data={
                    "type": "data", 
                    "progress": 1.0, 
                    "tracking_progress": 1.0,
                    "detection_progress": 1.0
                },
                status=status
            )
        
        elif status == "error":
            # Check both tracking and detection for errors
            tracking_msg = get_task_status_message(video, "tracking").split("--")[0]
            detection_msg = get_task_status_message(video, "detection").split("--")[0]
            # Use the error message from whichever task has an error
            if "Error" in tracking_msg:
                error_message = tracking_msg
            elif "Error" in detection_msg:
                error_message = detection_msg
            else:
                error_message = "Error #500: AI processing error"
            return ProgressPublic(
                data={"message": error_message},
                status=status
            )
        
        else:
            logger.warning(f"Unknown status '{status}' for data task of video {video.game_id}")
            return ProgressPublic(
                data={"message": f"Unknown status: {status}"},
                status="error"
            )
            
    except Exception as e:
        logger.error(f"Error in handle_data_progress for video {video.game_id}: {e}")
        return ProgressPublic(
            data={"message": "Internal error getting data progress"},
            status="error"
        )

async def handle_mask_progress(video: Video) -> ProgressPublic:
    """Handle segmentation progress with improved error handling"""
    try:
        queue_service = get_queue_service()
        
        progress_data = video.video_processing_progress or {
            "video": 0, "data": {"tracking": 0, "detection": 0}, "mask": 0
        }
        
        # Find mask task in video_data_to_load
        mask_task = next((task for task in video.video_data_to_load if task['type'] == 'mask'), None)
        if not mask_task:
            logger.warning(f"Mask task not found for video {video.game_id}")
            return ProgressPublic(
                data={"message": "Mask task configuration not found"},
                status="error"
            )

        status = mask_task.get('status', 'pending')
        logger.debug(f"Mask task for video {video.game_id} status: {status}")
        
        if status == "pending":
            # Get queue positions
            positions = {}
            
            segmentation_task_id = queue_service.get_task_id('segmentation', video.game_id)
            if segmentation_task_id:
                positions['segmentation'] = queue_service.get_task_position('segmentation', segmentation_task_id)
            
            return ProgressPublic(
                data={
                    "position": positions.get('segmentation', "unknown"),
                },
                status=status
            )
        
        elif status == "ongoing":
            return ProgressPublic(
                data={
                    'type': 'mask',
                    'progress': max(0, min(1, progress_data['mask'] / 100))
                },
                status=status
            )
            
        elif status == "finished":
            return ProgressPublic(
                data={
                    "type": "mask", 
                    "progress": 1.0
                },
                status=status
            )
        
        elif status == "error":
            error_message = get_task_status_message(video, "segmentation").split("--")[0]
            return ProgressPublic(
                data={"message": error_message},
                status=status
            )
        
        else:
            logger.warning(f"Unknown status '{status}' for mask task of video {video.game_id}")
            return ProgressPublic(
                data={"message": f"Unknown status: {status}"},
                status="error"
            )
            
    except Exception as e:
        logger.error(f"Error in handle_mask_progress for video {video.game_id}: {e}")
        return ProgressPublic(
            data={"message": "Internal error getting mask progress"},
            status="error"
        )

@router.get("/admin/queue-stats")
async def get_queue_stats(
    current_user: CurrentUser
) -> dict:
    """Get comprehensive queue statistics for monitoring (admin only)"""
    try:
        # Check if user is superuser
        if not current_user.is_superuser:
            raise HTTPException(
                status_code=403,
                detail={"status": "error", "data": {"message": "Admin access required"}}
            )
        
        queue_service = get_queue_service()
        stats = queue_service.get_queue_stats()
        
        return {
            "status": "success",
            "data": stats
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting queue stats: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": "Internal server error"}}
        )

@router.post("/admin/queue-reset")
async def reset_queue(
    current_user: CurrentUser,
    queue_name: Optional[str] = None
) -> dict:
    """Reset specific queue or all queues (admin only)"""
    try:
        # Check if user is superuser
        if not current_user.is_superuser:
            raise HTTPException(
                status_code=403,
                detail={"status": "error", "data": {"message": "Admin access required"}}
            )
        
        queue_service = get_queue_service()
        success = queue_service.reset_queue(queue_name)
        
        if success:
            message = f"Successfully reset {queue_name if queue_name else 'all queues'}"
            logger.info(f"Admin {current_user.email} reset queues: {queue_name or 'all'}")
        else:
            message = f"Failed to reset {queue_name if queue_name else 'some queues'}"
            logger.warning(f"Failed queue reset by admin {current_user.email}: {queue_name or 'all'}")
        
        return {
            "status": "success" if success else "partial",
            "data": {"message": message}
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error resetting queue: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": "Internal server error"}}
        )


