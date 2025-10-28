from typing import Any

from loguru import logger
from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.api.deps import CurrentUser, SessionDep
from app.models import Video, ProgressPublic, ProcessingStatus
from app.tools.queue_service import get_queue_service

router = APIRouter()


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


