from datetime import datetime
import json
from typing import Optional, Dict, Any
from loguru import logger
from sqlmodel import select
from app.models import Video, VideoUpdate
from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
import redis
import asyncio
from sqlmodel import Session
from app.core.db import engine
from app.models import User

def init_redis():
    try:
        redis_client = redis.StrictRedis(
            host=settings.REDIS_HOST, 
            port=settings.REDIS_PORT, 
            db=settings.REDIS_DB,
            password=settings.REDIS_PASSWORD,
            ssl=True)
        return redis_client
    except Exception as e:
        raise e
    
async def get_superuser(session: Session) -> User:
    """Get the first superuser from database"""
    statement = select(User).where(User.is_superuser == True)
    superuser = session.exec(statement).first()
    if not superuser:
        raise ValueError("No superuser found in database")
    return superuser


class ProgressHandler:
    def __init__(self, redis_client):
        self.redis_client = redis_client
        self.PROGRESS_QUEUE = settings.VIDEO_PROGRESS_QUEUE
        
        # Group tasks by type for better organization
        self.TASK_TYPES = {
            'video': ['encode_video'],
            'data': {
                'tracking': ['tracking'],
                'pose_estimation': ['pose_estimation']
            },
            'mask': ['segmentation']
        }

    async def update_database_status(self, session: SessionDep, current_user: CurrentUser, video_id: str, task_type: str, progress: float, status: str, updated_video_meta: Optional[dict] = None):
        """Update database status for a video"""
        try:
            statement = select(Video).where(Video.game_id == video_id).with_for_update()
            video = session.exec(statement).first()
            
            if not video:
                logger.error(f"Video not found: {video_id}")
                return

            # Get current progress or initialize
            current_progress = dict(video.video_processing_progress or {
                "overall": 0,
                "video": 0,
                "data": {"tracking": 0, "pose_estimation": 0},
                "mask": 0
            })
            
            if updated_video_meta:
                logger.info(f"[Updated video meta].")
                video.video_start_frame = updated_video_meta.get('video_start_frame')
                video.video_max_frame = updated_video_meta.get('video_max_frame')
                video.video_fps = updated_video_meta.get('video_fps')
                video.video_duration = updated_video_meta.get('video_duration')
                video.video_width = updated_video_meta.get('video_width')
                video.video_height = updated_video_meta.get('video_height')

            # Update specific task type progress only if the new progress is greater
            if task_type in self.TASK_TYPES['video']:
                current_progress['video'] = max(current_progress['video'], round(progress * 100))
            elif task_type in self.TASK_TYPES['data']['tracking']:
                current_progress['data']['tracking'] = max(current_progress['data']['tracking'], round(progress * 100))
            elif task_type in self.TASK_TYPES['data']['pose_estimation']:
                current_progress['data']['pose_estimation'] = max(current_progress['data']['pose_estimation'], round(progress * 100))
            elif task_type in self.TASK_TYPES['mask']:
                current_progress['mask'] = max(current_progress['mask'], round(progress * 100))

            # Calculate overall progress
            data_progress = (current_progress['data']['tracking'] + 
                           current_progress['data']['pose_estimation']) / 2
            
            current_progress['overall'] = round(
                (current_progress['video'] + data_progress + current_progress['mask']) / 3
            )

            # Update video_data_to_load status
            updated_data_to_load = []
            for entry in video.video_data_to_load:
                entry_dict = entry.copy()
                if entry_dict['status'] != 'finished':  # Check if status is not 'finished'
                    if (entry_dict['type'] == 'video' and task_type in self.TASK_TYPES['video']) or \
                       (entry_dict['type'] == 'mask' and task_type in self.TASK_TYPES['mask']):
                        entry_dict['status'] = status
                    elif entry_dict['type'] == 'data':
                        if task_type in [*self.TASK_TYPES['data']['tracking'], 
                                       *self.TASK_TYPES['data']['pose_estimation']]:
                            if entry_dict['status'] == 'half-finished':
                                # If already half-finished and receiving another finished status
                                if status == 'finished':
                                    entry_dict['status'] = 'finished'
                            else:
                                # If receiving first finished status, set to half-finished
                                if status == 'finished':
                                    entry_dict['status'] = 'half-finished'
                                else:
                                    entry_dict['status'] = status
                updated_data_to_load.append(entry_dict)

            video.video_data_to_load = updated_data_to_load
            video.video_processing_progress = current_progress

            if current_progress['overall'] >= 99:
                video.video_processing_status = "Processing completed"
                video.video_upload_comp_dt = datetime.now()
            elif current_progress['overall'] > 0:
                video.video_processing_status = "Processing in progress"

            session.add(video)
            session.commit()
            session.refresh(video)

        except Exception as e:
            logger.error(f"Error updating database status: {str(e)}")
            session.rollback()
            raise

async def process_progress_message(message: dict):
    """Process a single progress message"""
    session = Session(engine)
    try:
        video_id = message.get('video_id')
        task_type = message.get('task_type')
        progress = float(message.get('progress', 0))
        status = message.get('status', 'pending')
        updated_video_meta = message.get('updated_video_meta', None)
        
        if not all([video_id, task_type]):
            logger.error("Missing required fields in progress message")
            return
        
        # Get superuser
        superuser = await get_superuser(session)
        
        # Update database with progress
        await progress_handler.update_database_status(
            session=session,
            current_user=superuser,
            video_id=video_id,
            task_type=task_type,
            progress=progress,
            status=status,
            updated_video_meta=updated_video_meta
        )
        
    except Exception as e:
        logger.error(f"Error processing progress message: {str(e)}")
        session.rollback()
    finally:
        session.close()

async def start_progress_consumer():
    """Start consuming progress updates from Redis Queue"""
    logger.info(f"Starting progress consumer... for queue {progress_handler.PROGRESS_QUEUE}")
    
    while True:
        try:
            # Get all messages currently in the queue
            while True:
                message = redis_client.lpop(progress_handler.PROGRESS_QUEUE)
                
                if not message:
                    break
                    
                logger.debug(f"Message received: {message}")
                message_dict = json.loads(message)
                await process_progress_message(message_dict)
            
            await asyncio.sleep(0.1)
                        
        except redis.RedisError as e:
            logger.error(f"Redis error in progress consumer: {str(e)}")
            await asyncio.sleep(5)  # Longer wait on Redis errors
        except Exception as e:
            logger.error(f"Unexpected error in progress consumer: {str(e)}")
            await asyncio.sleep(1)

redis_client = init_redis()
progress_handler = ProgressHandler(redis_client)