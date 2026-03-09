from datetime import datetime
import json
from typing import Optional, Dict, Any, List
from loguru import logger
from sqlmodel import select, func
from app.models import Video, VideoUpdate, User, VideoType
from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.utils import generate_upload_complete_email, send_email
import redis
import asyncio
from sqlmodel import Session
from app.core.db import engine
from pydantic import BaseModel, field_validator
from enum import Enum
import copy

class TaskStatus(str, Enum):
    PENDING = "pending"
    ONGOING = "ongoing"
    MERGING = "merging"
    FINISHED = "finished"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"

class TaskType(str, Enum):
    ENCODE_VIDEO = "encode_video"
    TRACKING = "tracking"
    DETECTION = "detection"
    SEGMENTATION = "segmentation"
    DATA_POST_PROCESSING = "data_post_processing"
    SOURCE_SPRITE = "source_sprite"
    SOURCE_PROCESSING = "source_processing"

class ProgressMessage(BaseModel):
    video_id: str
    task_type: str
    progress: float
    status: str
    updated_video_meta: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    
    @field_validator('progress')
    def validate_progress(cls, v):
        return max(0.0, min(1.0, v))  # Clamp between 0 and 1
    
    @field_validator('status')
    def validate_status(cls, v):
        if v not in [status.value for status in TaskStatus]:
            raise ValueError(f"Invalid status: {v}")
        return v
    
async def get_superuser(session: Session) -> User:
    """Get the first superuser from database"""
    statement = select(User).where(User.is_superuser == True)
    superuser = session.exec(statement).first()
    if not superuser:
        raise ValueError("No superuser found in database")
    return superuser


class ProgressHandler:
    def __init__(self):
        self.redis_client = self._init_redis()
        self.progress_queue = settings.VIDEO_PROGRESS_QUEUE
        
        # Simplified task type mapping
        self.task_type_mapping = {
            TaskType.ENCODE_VIDEO: "video",
            TaskType.TRACKING: "data.tracking",
            TaskType.DETECTION: "data.detection",
            TaskType.SEGMENTATION: "mask",
            TaskType.DATA_POST_PROCESSING: "data.post_processing",
            TaskType.SOURCE_PROCESSING: "source"
        }
        
        # Default progress structure
        self.default_progress = {
            "video": 0,
            "data": {"tracking": 0, "detection": 0, "post_processing": 0},
            "mask": 0,
            "source": 0
        }
    
    def _init_redis(self) -> redis.StrictRedis:
        """Initialize Redis connection with proper error handling"""
        try:
            # SSL should be disabled for local development , not for azure redis
            use_ssl = settings.ENVIRONMENT != "local" or settings.REDIS_HOST.endswith("windows.net")
            return redis.StrictRedis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                db=settings.REDIS_DB,
                password=settings.REDIS_PASSWORD,
                ssl=use_ssl,
                socket_timeout=5,
                socket_connect_timeout=5,
                retry_on_timeout=True
            )
        except Exception as e:
            logger.error(f"Failed to initialize Redis: {e}")
            raise

    def _update_video_metadata(self, video: Video, metadata: Dict[str, Any]) -> None:
        """Update video metadata fields"""
        metadata_fields = [
            'video_start_frame', 'video_max_frame', 'video_fps',
            'video_duration', 'video_width', 'video_height'
        ]
        
        for field in metadata_fields:
            if field in metadata:
                setattr(video, field, metadata[field])
        
        logger.info("Updated video metadata")
    
    def _update_progress_for_task(self, current_progress: Dict, task_type: str, progress: float) -> None:
        """Update progress for specific task type"""
        progress_percent = max(0, min(100, round(progress * 100)))
        
        # Use task type mapping for cleaner logic
        if task_type == TaskType.ENCODE_VIDEO:
            current_progress['video'] = max(current_progress['video'], progress_percent)
        elif task_type == TaskType.TRACKING:
            print(f"Tracking progress: {progress_percent}")
            current_progress['data']['tracking'] = max(current_progress['data']['tracking'], progress_percent)
        elif task_type == TaskType.DETECTION:
            print(f"Detection progress: {progress_percent}")
            current_progress['data']['detection'] = max(current_progress['data']['detection'], progress_percent)
        elif task_type == TaskType.SEGMENTATION:
            current_progress['mask'] = max(current_progress['mask'], progress_percent)
        elif task_type == TaskType.DATA_POST_PROCESSING:
            current_progress['data']['post_processing'] = max(current_progress['data']['post_processing'], progress_percent)
        elif task_type == TaskType.SOURCE_PROCESSING:
            current_progress['source'] = max(current_progress.get('source', 0), progress_percent)
        else:
            logger.warning(f"Unknown task type: {task_type}")
    
    
    def _update_data_to_load_status(self, video_data_to_load: List, task_type: str, status: str, progress: Dict) -> List:
        """Update video_data_to_load status with cleaner logic"""
        updated_data = []
        
        for entry in video_data_to_load:
            entry_dict = entry.copy()
            
            # Skip if already finished
            if entry_dict['status'] == TaskStatus.FINISHED:
                updated_data.append(entry_dict)
                continue
            
            # Special case: when encode_video is finished, mark sprite, webvtt, and thumbnail as finished too
            if (task_type == TaskType.ENCODE_VIDEO and 
                status == TaskStatus.FINISHED and 
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.FINISHED
                updated_data.append(entry_dict)
                continue
            
            # Special case: when source_processing is finished, mark sprite, webvtt, and thumbnail as finished too
            if (task_type == TaskType.SOURCE_PROCESSING and 
                status == TaskStatus.FINISHED and 
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.FINISHED
                updated_data.append(entry_dict)
                continue
            
            # Special case: when encode_video or source_processing errors, mark related assets as error too
            if (task_type in [TaskType.ENCODE_VIDEO, TaskType.SOURCE_PROCESSING] and 
                status == TaskStatus.ERROR and 
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.ERROR
                updated_data.append(entry_dict)
                continue
            
            # Update status based on entry type and task type
            if self._should_update_entry_status(entry_dict['type'], task_type):
                if entry_dict['type'] == 'data':
                    # Data is only marked as finished when merge completes
                    if task_type == TaskType.DATA_POST_PROCESSING and status == TaskStatus.FINISHED:
                        entry_dict['status'] = TaskStatus.FINISHED
                    elif task_type in [TaskType.TRACKING, TaskType.DETECTION]:
                        # For tracking/detection, update to ongoing but never to finished
                        if status == TaskStatus.FINISHED:
                            # Check if both tracking and detection are complete
                            if (progress['data'].get('tracking', 0) >= 100 and 
                                progress['data'].get('detection', 0) >= 100):
                                # Both complete but waiting for merge
                                entry_dict['status'] = TaskStatus.MERGING
                            else:
                                entry_dict['status'] = TaskStatus.ONGOING
                        else:
                            entry_dict['status'] = status
                    else:
                        entry_dict['status'] = status
                else:
                    entry_dict['status'] = status
            
            updated_data.append(entry_dict)
        
        return updated_data
    
    def _should_update_entry_status(self, entry_type: str, task_type: str) -> bool:
        """Check if entry status should be updated for given task type"""
        update_mapping = {
            'video': [TaskType.ENCODE_VIDEO],
            'mask': [TaskType.SEGMENTATION],
            'data': [TaskType.TRACKING, TaskType.DETECTION, TaskType.DATA_POST_PROCESSING]
        }
        return task_type in update_mapping.get(entry_type, [])
    
    def _initialize_status_dict(self, current_status: Optional[Dict[str, str]]) -> Dict[str, str]:
        """Initialize or ensure status dict has all required keys"""
        # Handle None or string (backward compatibility during migration)
        if current_status is None or isinstance(current_status, str):
            return {
                "encode_video": "pending",
                "tracking": "pending",
                "detection": "pending",
                "segmentation": "pending",
                "data_post_processing": "pending",
                "source_processing": "pending",
                "overall": "Not started"
            }
        
        # Ensure all keys exist in existing dict
        required_keys = ["encode_video", "tracking", "detection", "segmentation", "data_post_processing", "source_processing", "overall"]
        for key in required_keys:
            if key not in current_status:
                current_status[key] = "pending"
        
        return current_status
    
    def _is_processing_complete(self, video_data_to_load: List, progress: Dict, status_dict: Dict[str, str]) -> bool:
        """Check if all required processing components are complete or skipped"""
        # Check if a task is complete or skipped
        def is_task_done(task_name: str) -> bool:
            return status_dict.get(task_name) in [TaskStatus.FINISHED, TaskStatus.SKIPPED]
        
        # Check video encoding (always required for clips) or source_processing (for source videos)
        # At least one of these should be done
        encode_done = is_task_done("encode_video")
        source_done = is_task_done("source_processing")
        
        if not (encode_done or source_done):
            return False
        
        # Check data tasks (tracking, detection, post_processing)
        data_task = next((task for task in video_data_to_load if task['type'] == 'data'), None)
        if data_task:
            if data_task['status'] == 'skipped':
                # Data processing is skipped, no need to check
                pass
            elif data_task['status'] != TaskStatus.FINISHED:
                # Data processing is required but not finished
                return False
        
        # Check mask/segmentation
        mask_task = next((task for task in video_data_to_load if task['type'] == 'mask'), None)
        if mask_task:
            if mask_task['status'] == 'skipped':
                # Mask processing is skipped, no need to check
                pass
            elif mask_task['status'] != TaskStatus.FINISHED:
                # Mask processing is required but not finished
                return False
        
        return True

    def _check_group_completion_and_send_email(self, session: Session, video: Video) -> None:
        """
        Check if all videos in the same upload group are finished.
        If all are finished, send a completion email to the user.
        
        Note: Only considers videos WITHOUT a parent (i.e., original uploads, not clips
        created from trimming). This prevents duplicate emails when clips derived from
        batch-uploaded source videos finish processing.
        """
        if not video.upload_group_id:
            return
        
        # Skip if this video is a clip derived from trimming (has a parent video)
        # Batch completion emails are only for original uploads, not clips
        if video.parent_video_id is not None:
            return

        # Parse expected count from group ID if available (format: batch_id:count)
        expected_count = None
        group_id_to_query = video.upload_group_id
        if ":" in video.upload_group_id:
            try:
                parts = video.upload_group_id.split(":")
                group_id_to_query = video.upload_group_id # keep full string for query
                expected_count = int(parts[-1])
            except (ValueError, IndexError):
                expected_count = None

        # Count all videos in this group that are NOT derived from trimming
        # (i.e., original batch uploads only, not clips created later)
        statement = select(Video).where(
            Video.upload_group_id == group_id_to_query,
            Video.parent_video_id == None  # Only original uploads, not clips from trimming
        )
        group_videos = session.exec(statement).all()
        
        if not group_videos:
            return
            
        # If we have an expected count, check if we have enough videos yet
        if expected_count is not None and len(group_videos) < expected_count:
            logger.debug(f"Group {group_id_to_query} not complete yet: {len(group_videos)}/{expected_count} videos registered")
            return

        all_finished = True
        for v in group_videos:
            # A video is finished if it has a completion timestamp
            if not v.video_upload_comp_dt:
                all_finished = False
                break
        
        if all_finished:
            # Use Redis to ensure we only send one email per group
            redis_key = f"email_sent:{group_id_to_query}"
            if self.redis_client.setnx(redis_key, "1"):
                # Set expiry for the key (24 hours)
                self.redis_client.expire(redis_key, 86400)
                
                logger.info(f"All videos in group {group_id_to_query} are finished. Sending email to user {video.user_id}")
                
                # Get user info
                user = session.get(User, video.user_id)
                if not user or not user.email:
                    logger.warning(f"User {video.user_id} not found or has no email. Cannot send completion email.")
                    return

                # Get video names for the batch
                video_names = [v.title for v in group_videos if v.title]
                # Send email
                try:
                    target_email = user.email
                    username = user.full_name or user.email
                    editor_url = "https://creator.athleo.ai"
                    
                    email_data = generate_upload_complete_email(
                        email_to=target_email,
                        username=username,
                        editor_url=editor_url,
                        video_names=video_names,
                    )
                    
                    send_email(
                        email_to=target_email,
                        subject=email_data.subject,
                        html_content=email_data.html_content
                    )
                    logger.info(f"Successfully sent group completion email to {target_email}")
                except Exception as e:
                    logger.error(f"Failed to send completion email for group {video.upload_group_id}: {e}")
    
    async def update_database_status(self, session: SessionDep, current_user: CurrentUser, 
                                   video_id: str, task_type: str, progress: float, 
                                   status: str, updated_video_meta: Optional[dict] = None,
                                   error_message: Optional[str] = None):
        """Update database status for a video"""
        try:
            # Validate inputs
            if not video_id or not task_type:
                raise ValueError("video_id and task_type are required")
            
            # Get video with row-level locking
            statement = select(Video).where(Video.game_id == video_id).with_for_update()
            video = session.exec(statement).first()
            
            if not video:
                logger.error(f"Video not found: {video_id}")
                return
            
            # Initialize or get current progress with deep copy to avoid shared references
            current_progress = copy.deepcopy(video.video_processing_progress or self.default_progress)
            
            # Update video metadata if provided
            if updated_video_meta:
                self._update_video_metadata(video, updated_video_meta)
            
            # Update progress for specific task
            self._update_progress_for_task(current_progress, task_type, progress)
            
            # Update video_data_to_load status
            video.video_data_to_load = self._update_data_to_load_status(
                video.video_data_to_load, task_type, status, current_progress
            )
            
            # Update video progress
            video.video_processing_progress = current_progress
            
            # Initialize/ensure status dict structure (use deep copy to ensure SQLAlchemy detects changes)
            status_dict = copy.deepcopy(self._initialize_status_dict(video.video_processing_status))
            
            # Update task-specific status
            if status == TaskStatus.ERROR and error_message:
                status_dict[task_type] = f"Error {error_message}"
                logger.info(f"Video {video_id} processing failed for task {task_type}: {error_message}")
            else:
                status_dict[task_type] = status
            
            # Update overall status based on completion
            if self._is_processing_complete(video.video_data_to_load, current_progress, status_dict):
                # Check if any tasks were skipped
                has_skipped_tasks = any(
                    task['status'] == 'skipped' 
                    for task in video.video_data_to_load 
                    if task['type'] in ['data', 'mask']
                )
                
                # Check if this is a source video (source_processing finished, encode_video skipped)
                is_source_video = (
                    status_dict.get("source_processing") == TaskStatus.FINISHED and
                    status_dict.get("encode_video") == TaskStatus.SKIPPED
                )
                
                if is_source_video:
                    status_dict["overall"] = "Source video sprite generation completed"
                elif has_skipped_tasks:
                    status_dict["overall"] = "Transcoding completed (AI processing skipped)"
                else:
                    status_dict["overall"] = "All completed"
                
                # Set completion timestamp if not already set
                if not video.video_upload_comp_dt:
                    video.video_upload_comp_dt = datetime.now()
                    logger.info(f"Video {video_id} processing completed")
            elif any("Error" in v for v in status_dict.values() if v != status_dict.get("overall")):
                # If any task has an error, mark overall as error
                # Provide more specific error message for source videos
                if status_dict.get("source_processing") and "Error" in status_dict.get("source_processing", ""):
                    status_dict["overall"] = "Error in source video processing"
                else:
                    status_dict["overall"] = "Error in processing"
            else:
                status_dict["overall"] = "Processing"
            
            # Set the updated status dict
            video.video_processing_status = status_dict

            
            # Commit changes
            session.add(video)
            session.commit()
            session.refresh(video)
            
            if status in (TaskStatus.FINISHED, TaskStatus.ERROR):
                try:
                    self.redis_client.expire(video_id, 86400)
                except Exception:
                    pass
            
            # If the video just finished, check for group completion
            if video.video_upload_comp_dt and status == TaskStatus.FINISHED:
                self._check_group_completion_and_send_email(session, video)
            
            logger.debug(f"Updated video {video_id}: {task_type} -> {progress*100:.1f}% ({status})")
            
        except Exception as e:
            logger.error(f"Error updating database status for {video_id}: {str(e)}")
            session.rollback()
            raise

    async def _validate_and_parse_message(self, message_data: dict) -> ProgressMessage:
        """Validate and parse progress message"""
        try:
            return ProgressMessage(**message_data)
        except Exception as e:
            logger.error(f"Invalid message format: {e}")
            raise ValueError(f"Invalid message format: {e}")
    
    async def process_progress_message(self, message: dict) -> bool:
        """Process a single progress message with improved error handling"""
        session = None
        try:
            # Validate message format
            progress_msg = await self._validate_and_parse_message(message)
            
            # Create new session
            session = Session(engine)
            
            # Get superuser
            superuser = await get_superuser(session)
            
            # Update database with progress
            await self.update_database_status(
                session=session,
                current_user=superuser,
                video_id=progress_msg.video_id,
                task_type=progress_msg.task_type,
                progress=progress_msg.progress,
                status=progress_msg.status,
                updated_video_meta=progress_msg.updated_video_meta,
                error_message=progress_msg.error
            )
            
            return True
            
        except ValueError as e:
            logger.error(f"Validation error in progress message: {e}")
            return False
        except Exception as e:
            logger.error(f"Error processing progress message: {e}")
            if session:
                session.rollback()
            return False
        finally:
            if session:
                session.close()

    async def _process_queue_batch(self) -> int:
        """Process a batch of messages from the queue"""
        processed_count = 0
        
        while True:
            try:
                message = self.redis_client.lpop(self.progress_queue)
                if not message:
                    break
                
                logger.debug(f"Processing message: {message.decode('utf-8')[:100]}...")
                message_dict = json.loads(message)
                
                success = await self.process_progress_message(message_dict)
                if success:
                    processed_count += 1
                else:
                    logger.warning(f"Failed to process message: {message_dict.get('video_id', 'unknown')}")
                    
            except json.JSONDecodeError as e:
                logger.error(f"Invalid JSON in message: {e}")
            except Exception as e:
                logger.error(f"Error processing individual message: {e}")
        
        return processed_count
    
    async def start_progress_consumer(self, max_retries: int = 3):
        """Start consuming progress updates from Redis Queue with improved error handling"""
        retry_count = 0
        
        while True:
            try:
                # Process batch of messages
                processed = await self._process_queue_batch()
                
                if processed > 0:
                    logger.debug(f"Processed {processed} messages")
                    retry_count = 0  # Reset retry count on successful processing
                
                # Short sleep between polling cycles
                await asyncio.sleep(0.1)
                
            except redis.RedisError as e:
                retry_count += 1
                logger.error(f"Redis error in progress consumer (attempt {retry_count}): {e}")
                
                if retry_count >= max_retries:
                    logger.critical(f"Max retries ({max_retries}) reached. Attempting to reconnect...")
                    try:
                        self.redis_client = self._init_redis()
                        retry_count = 0
                        logger.info("Redis reconnection successful")
                    except Exception as reconnect_error:
                        logger.critical(f"Redis reconnection failed: {reconnect_error}")
                        await asyncio.sleep(30)  # Long wait before retry
                else:
                    await asyncio.sleep(min(5 * retry_count, 30))  # Exponential backoff
                    
            except Exception as e:
                logger.error(f"Unexpected error in progress consumer: {e}")
                await asyncio.sleep(1)

# Global instance - should be initialized once
_progress_handler_instance = None

def get_progress_handler() -> ProgressHandler:
    """Get or create the global progress handler instance"""
    global _progress_handler_instance
    if _progress_handler_instance is None:
        _progress_handler_instance = ProgressHandler()
    return _progress_handler_instance

# For backward compatibility
progress_handler = get_progress_handler()

# Main consumer function for external use
async def start_progress_consumer():
    """Start the progress consumer (wrapper for backward compatibility)"""
    handler = get_progress_handler()
    await handler.start_progress_consumer()
