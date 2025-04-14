import json
import uuid
from datetime import datetime
from typing import Any, Optional
from loguru import logger
import requests
from fastapi import APIRouter, File, HTTPException, UploadFile, Form, BackgroundTasks
from sqlmodel import select
from app.api.deps import CurrentUser, SessionDep
from app.api.routes.videos import create_video, update_video
from app.tools.azure import upload_file_to_blob_storage
from app.models import Video, VideoCreate, UploadPublic, UploadBase, VideoUpdate, UserRegister
from app.tools.queue import queue_service
from app.utils import download_video_from_url, generate_temp_password_email
import asyncio
from app.models import ProcessingStatus
from app.core.config import settings
from app import crud
import secrets
import string
from app.api.routes.users import register_user
from app.utils import send_email

router = APIRouter()
    
# ip addr show docker0  
ENVIRONMENT = settings.ENVIRONMENT
ORCHESTRATOR_APP_URL = "http://172.17.0.1:5000" if ENVIRONMENT == "local" else settings.ORCHESTRATOR_APP_URL
BLOB_CONTAINER = "dev" if ENVIRONMENT in ("local", "staging") else "web"


@router.post("/videos/upload", response_model=UploadPublic)
async def upload_video(
    background_tasks: BackgroundTasks,
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: Optional[str] = Form(None),
    sports_type: str = Form(...),
    debug: int = Form(0),
    video_trim_start: float = Form(-1.0),
    video_trim_end: float = Form(-1.0),
    url: Optional[str] = Form(None),
    video_file: Optional[UploadFile] = File(None),
    target_user_email: Optional[str] = Form(None),
) -> Any:
    date = datetime.now().strftime("%m%d%y")
    video_id = f"{date}-{uuid.uuid4()}"
    logger.info(f"[Received upload request] - {video_id}.")
    # Convert form fields to UploadBase model
    upload_in = UploadBase(
        project_id=project_id,
        tier=current_user.tier,
        sports_type=sports_type,
        debug=debug,
        video_trim_start=video_trim_start,
        video_trim_end=video_trim_end,
        url=url,
        target_user_email=target_user_email
    )
    debug = upload_in.debug

    if not debug:
        if upload_in.target_user_email:
            target_user = crud.get_user_by_email(
                session=session, 
                email=upload_in.target_user_email
            )
            
            if not target_user:
                # Create new user using register_user function
                password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12))
                user_register = UserRegister(
                    email=upload_in.target_user_email,
                    password=password,
                    full_name=upload_in.target_user_email
                )
                _ = register_user(session=session, user_in=user_register)
                target_user = crud.get_user_by_email(
                    session=session, 
                    email=upload_in.target_user_email
                )

            # Use target_user instead of current_user for video creation
            current_user = target_user
            
            # After creating the new user
            if settings.emails_enabled:
                temp_password_email = generate_temp_password_email(
                    email_to=upload_in.target_user_email,
                    username=upload_in.target_user_email,  # or target_user.full_name if available
                    temp_password=password,
                    login_link="https://sportsbuddy.online"
                )
                send_email(
                    email_to=upload_in.target_user_email,
                    subject=temp_password_email.subject,
                    html_content=temp_password_email.html_content,
                )
        
          
        # check request content type
        if upload_in.url:
            video_file, check = await download_video_from_url(upload_in.url)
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

        
        tier = upload_in.tier
        sports_type = upload_in.sports_type
        project_id = upload_in.project_id
        video_trim_start = upload_in.video_trim_start
        video_trim_end = upload_in.video_trim_end
        
        if not video_file:
            error_message = {
                "status": "error",
                "data": {
                    "message": "No video file provided"
                }
            }
            logger.error(f"[Error: No video file provided].")
            raise HTTPException(status_code=400, detail=error_message)
        
        try:
            video_name_ext = video_file.filename
            video_name, file_ext = video_name_ext.split('.')[0], video_name_ext.split('.')[1]
            blob_folder_name = video_id
            
            # read the file content as bytes
            video_file_content = video_file.file.read()
            # rename the video file to the video_id
            new_video_name_ext = f"{video_id}.{file_ext}"
            
            upload_file_to_blob_storage(video_file_content, blob_folder_name, new_video_name_ext, BLOB_CONTAINER)
            logger.info(f"[Uploaded video to blob storage].")
        except Exception as e:
            error_message = {
                "status": "error",
                "data": {
                    "message": str(e)
                }
            }
            logger.error(f"[Error: Failed to upload video to blob storage].")
            raise HTTPException(status_code=500, detail=error_message)
        

        video_create = VideoCreate(
            title=video_name,
            video_name_extension=file_ext,
            game_id=video_id,
            user_id=current_user.id,
            video_upload_dt=datetime.now(),
            project_id=project_id,
            video_type=sports_type
        )
        
        # create video
        video_create = create_video(
            session=session, 
            current_user=current_user, 
            video_in=video_create
        )

        logger.info(f"[Submit pre-check task].")
        # send pre-check task to orchestrator app
        url = f'{ORCHESTRATOR_APP_URL}/pre_check'
        params = {
            'video_id': video_id,
            'video_name_ext': new_video_name_ext,
            'priority': tier,
            'blob_container': BLOB_CONTAINER,
            'video_trim_start': video_trim_start,
            'video_trim_end': video_trim_end
        }
        pre_check_response = requests.get(url, params=params)
        if pre_check_response.status_code != 200:
            logger.error(f"[Error: Failed to submit pre-check task].")
            raise HTTPException(status_code=pre_check_response.status_code, detail=pre_check_response.json())
        
        video_meta = pre_check_response.json().get("data")
        video_database_id = video_create.id
        # append video_create.id to video_meta
        video_meta["id"] = video_database_id
        
        # Update video meta to database
        video_update = VideoUpdate(
            video_start_frame=video_meta.get("video_start_frame"),
            video_max_frame=video_meta.get("video_max_frame"),
            video_fps=video_meta.get("video_fps"),
            video_duration=video_meta.get("video_duration"),
            video_width=video_meta.get("video_width"),
            video_height=video_meta.get("video_height"),
            video_player_meta=video_meta.get("video_player_meta"),
            video_upload_dt=datetime.now(),
            video_processing_status="Pre-check finished",
        )
        _ = update_video(session=session, current_user=current_user, id=video_database_id, video_in=video_update)
        logger.info(f"[Added video meta to database].")

        async def process_video_async(id: int):
            logger.info(f"[Checking encode progress].")
            while True:
                # Access the video processing progress
                statement = select(Video).where(Video.id == id)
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
        

        # Add the background task
        background_tasks.add_task(
            process_video_async,
            video_database_id
        )
        logger.info(f"[Submitted video processing task].")
        logger.info(f"[Finished upload request] - {video_id}.")
        
        return UploadPublic(data=video_meta, status="success")
    else:
        project_id = upload_in.project_id
        # fake video meta
        video_create = VideoCreate(
            title="testVideo",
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
        return UploadPublic(data=video_meta, status="success")
    
    
@router.get("/videos/{id}/progress")
async def get_progress(
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    type: str
):
    # Get the video using the video_id
    video = session.exec(select(Video).where(Video.id == id)).one()
    
    try:
        if type == "video":
            return await handle_video_progress(video)
        elif type == "data":
            return await handle_data_progress(video)
        elif type == "mask":
            return await handle_mask_progress(video)
        else:
            raise HTTPException(
                status_code=400,
                detail={"status": "error", "data": {"message": f"Invalid progress type: {type}"}}
            )
    except Exception as e:
        logger.error(f"Error getting progress for video {id}: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail={"status": "error", "data": {"message": "Internal server error"}}
        )

async def handle_video_progress(video: Video) -> UploadPublic:
    """Handle video encoding progress"""
    progress_data = video.video_processing_progress or {
        "overall": 0, "video": 0, "data": {"tracking": 0, "pose_estimation": 0}, "mask": 0
    }
    
    # Find video task in video_data_to_load
    video_task = next((task for task in video.video_data_to_load if task['type'] == 'video'), None)
    if not video_task:
        return UploadPublic(
            data={"message": "Video task not found"},
            status="error"
        )

    status = video_task.get('status', 'pending')
    
    if status == "pending":
        # Get queue position for encode_video task
        encode_task_id = queue_service.get_task_id('encode_video', video.game_id)
        position = queue_service.get_task_position('encode_video', encode_task_id) if encode_task_id else float('inf')
        return UploadPublic(data={"position": position}, status=status)
    
    elif status == "ongoing":
        return UploadPublic(
            data={
                "type": "video",
                "progress": progress_data['video'] / 100
            },
            status=status
        )
        
    elif status == "finished":
        return UploadPublic(
            data={"type": "video", "progress": 1.0},
            status=status
        )
    
    elif status == "error":
        return UploadPublic(
            data={"message": "Error during video encoding"},
            status=status
        )

async def handle_data_progress(video: Video) -> UploadPublic:
    """Handle tracking and pose estimation progress"""
    progress_data = video.video_processing_progress or {
        "overall": 0, "video": 0, "data": {"tracking": 0, "pose_estimation": 0}, "mask": 0
    }
    
    # Find data task in video_data_to_load
    data_task = next((task for task in video.video_data_to_load if task['type'] == 'data'), None)
    if not data_task:
        return UploadPublic(
            data={"message": "Data task not found"},
            status="error"
        )

    status = data_task.get('status', 'pending')
    
    if status == "pending":
        # Get queue positions for tracking and segmentation tasks
        tracking_task_id = queue_service.get_task_id('tracking', video.game_id)
        tracking_position = queue_service.get_task_position('tracking', tracking_task_id) if tracking_task_id else float('inf')
        
        segmentation_task_id = queue_service.get_task_id('segmentation', video.game_id)
        segmentation_position = queue_service.get_task_position('segmentation', segmentation_task_id) if segmentation_task_id else float('inf')
        
        return UploadPublic(
            data={
                "position": tracking_position,
                "overall_position": min(tracking_position, segmentation_position)
            },
            status=status
        )
    
    elif status == "ongoing" or status == "half-finished":
        # Calculate average progress of tracking and pose estimation
        tracking_progress = progress_data['data']['tracking'] / 100
        pose_estimation_progress = progress_data['data']['pose_estimation'] / 100
        
        return UploadPublic(
            data={
                'type': 'data',
                'progress': (tracking_progress + pose_estimation_progress) / 2,
                "overall_progress": progress_data['overall']
            },
            status="ongoing"
        )
        
    elif status == "finished":
        return UploadPublic(
            data={"type": "data", "progress": 1.0, "overall_progress": progress_data['overall']},
            status=status
        )
    
    elif status == "error":
        return UploadPublic(
            data={"message": "Error during data processing"},
            status=status
        )

async def handle_mask_progress(video: Video) -> UploadPublic:
    """Handle segmentation progress"""
    progress_data = video.video_processing_progress or {
        "overall": 0, "video": 0, "data": {"tracking": 0, "pose_estimation": 0}, "mask": 0
    }
    
    # Find mask task in video_data_to_load
    mask_task = next((task for task in video.video_data_to_load if task['type'] == 'mask'), None)
    if not mask_task:
        return UploadPublic(
            data={"message": "Mask task not found"},
            status="error"
        )

    status = mask_task.get('status', 'pending')
    
    if status == "pending":
        # Get queue positions
        segmentation_task_id = queue_service.get_task_id('segmentation', video.game_id)
        segmentation_position = queue_service.get_task_position('segmentation', segmentation_task_id) if segmentation_task_id else float('inf')
        
        tracking_task_id = queue_service.get_task_id('tracking', video.game_id)
        tracking_position = queue_service.get_task_position('tracking', tracking_task_id) if tracking_task_id else float('inf')
        
        return UploadPublic(
            data={
                "position": segmentation_position,
                "overall_position": min(tracking_position, segmentation_position)
            },
            status=status
        )
    
    elif status == "ongoing":
        return UploadPublic(
            data={
                'type': 'mask',
                'progress': progress_data['mask'] / 100,
                "overall_progress": progress_data['overall']
            },
            status=status
        )
        
    elif status == "finished":
        return UploadPublic(
            data={"type": "mask", "progress": 1.0, "overall_progress": progress_data['overall']},
            status=status
        )
    
    elif status == "error":
        return UploadPublic(
            data={"message": "Error during mask processing"},
            status=status
        )
