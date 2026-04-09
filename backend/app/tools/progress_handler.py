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


# =============================================================================
# Shared enums & models
# =============================================================================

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
    ACTION_SEGMENTATION = "action_segmentation"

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


# =============================================================================
# Base handler
# =============================================================================

class ProgressHandler:
    """Abstract base for pipeline-specific progress handlers."""

    HANDLED_TASKS: set = set()

    def __init__(self, redis_client=None):
        self.redis_client = redis_client

    def handles_task(self, task_type: str) -> bool:
        return task_type in self.HANDLED_TASKS

    async def update_database_status(self, session: Session, msg: ProgressMessage):
        raise NotImplementedError


# =============================================================================
# Video processing pipeline (encode → tracking → detection → segmentation → …)
# =============================================================================

class VideoProcessingProgressHandler(ProgressHandler):
    HANDLED_TASKS = {
        TaskType.ENCODE_VIDEO,
        TaskType.TRACKING,
        TaskType.DETECTION,
        TaskType.SEGMENTATION,
        TaskType.DATA_POST_PROCESSING,
        TaskType.SOURCE_SPRITE,
        TaskType.SOURCE_PROCESSING,
    }

    def __init__(self, redis_client=None):
        super().__init__(redis_client)
        self.task_type_mapping = {
            TaskType.ENCODE_VIDEO: "video",
            TaskType.TRACKING: "data.tracking",
            TaskType.DETECTION: "data.detection",
            TaskType.SEGMENTATION: "mask",
            TaskType.DATA_POST_PROCESSING: "data.post_processing",
            TaskType.SOURCE_PROCESSING: "source",
        }
        self.default_progress = {
            "video": 0,
            "data": {"tracking": 0, "detection": 0, "post_processing": 0},
            "mask": 0,
            "source": 0
        }

    # --- internal helpers (unchanged) ---

    def _update_video_metadata(self, video: Video, metadata: Dict[str, Any]) -> None:
        metadata_fields = [
            'video_start_frame', 'video_max_frame', 'video_fps',
            'video_duration', 'video_width', 'video_height'
        ]
        for field in metadata_fields:
            if field in metadata:
                setattr(video, field, metadata[field])
        logger.info("Updated video metadata")

    def _update_progress_for_task(self, current_progress: Dict, task_type: str, progress: float) -> None:
        progress_percent = max(0, min(100, round(progress * 100)))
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
        updated_data = []
        for entry in video_data_to_load:
            entry_dict = entry.copy()
            if entry_dict['status'] == TaskStatus.FINISHED:
                updated_data.append(entry_dict)
                continue
            if (task_type == TaskType.ENCODE_VIDEO and
                status == TaskStatus.FINISHED and
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.FINISHED
                updated_data.append(entry_dict)
                continue
            if (task_type == TaskType.SOURCE_PROCESSING and
                status == TaskStatus.FINISHED and
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.FINISHED
                updated_data.append(entry_dict)
                continue
            if (task_type in [TaskType.ENCODE_VIDEO, TaskType.SOURCE_PROCESSING] and
                status == TaskStatus.ERROR and
                entry_dict['type'] in ['sprite', 'webvtt', 'thumbnail']):
                entry_dict['status'] = TaskStatus.ERROR
                updated_data.append(entry_dict)
                continue
            if self._should_update_entry_status(entry_dict['type'], task_type):
                if entry_dict['type'] == 'data':
                    if task_type == TaskType.DATA_POST_PROCESSING and status == TaskStatus.FINISHED:
                        entry_dict['status'] = TaskStatus.FINISHED
                    elif task_type in [TaskType.TRACKING, TaskType.DETECTION]:
                        if status == TaskStatus.FINISHED:
                            if (progress['data'].get('tracking', 0) >= 100 and
                                progress['data'].get('detection', 0) >= 100):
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
        update_mapping = {
            'video': [TaskType.ENCODE_VIDEO],
            'mask': [TaskType.SEGMENTATION],
            'data': [TaskType.TRACKING, TaskType.DETECTION, TaskType.DATA_POST_PROCESSING]
        }
        return task_type in update_mapping.get(entry_type, [])

    def _initialize_status_dict(self, current_status: Optional[Dict[str, str]]) -> Dict[str, str]:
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
        required_keys = ["encode_video", "tracking", "detection", "segmentation", "data_post_processing", "source_processing", "overall"]
        for key in required_keys:
            if key not in current_status:
                current_status[key] = "pending"
        return current_status

    def _is_processing_complete(self, video_data_to_load: List, progress: Dict, status_dict: Dict[str, str]) -> bool:
        def is_task_done(task_name: str) -> bool:
            return status_dict.get(task_name) in [TaskStatus.FINISHED, TaskStatus.SKIPPED]
        encode_done = is_task_done("encode_video")
        source_done = is_task_done("source_processing")
        if not (encode_done or source_done):
            return False
        data_task = next((task for task in video_data_to_load if task['type'] == 'data'), None)
        if data_task:
            if data_task['status'] == 'skipped':
                pass
            elif data_task['status'] != TaskStatus.FINISHED:
                return False
        mask_task = next((task for task in video_data_to_load if task['type'] == 'mask'), None)
        if mask_task:
            if mask_task['status'] == 'skipped':
                pass
            elif mask_task['status'] != TaskStatus.FINISHED:
                return False
        return True

    def _check_group_completion_and_send_email(self, session: Session, video: Video) -> None:
        if not video.upload_group_id:
            return
        if video.parent_video_id is not None:
            return
        expected_count = None
        group_id_to_query = video.upload_group_id
        if ":" in video.upload_group_id:
            try:
                parts = video.upload_group_id.split(":")
                group_id_to_query = video.upload_group_id
                expected_count = int(parts[-1])
            except (ValueError, IndexError):
                expected_count = None
        statement = select(Video).where(
            Video.upload_group_id == group_id_to_query,
            Video.parent_video_id == None
        )
        group_videos = session.exec(statement).all()
        if not group_videos:
            return
        if expected_count is not None and len(group_videos) < expected_count:
            logger.debug(f"Group {group_id_to_query} not complete yet: {len(group_videos)}/{expected_count} videos registered")
            return
        all_finished = True
        for v in group_videos:
            if not v.video_upload_comp_dt:
                all_finished = False
                break
        if all_finished:
            redis_key = f"email_sent:{group_id_to_query}"
            if self.redis_client.setnx(redis_key, "1"):
                self.redis_client.expire(redis_key, 86400)
                logger.info(f"All videos in group {group_id_to_query} are finished. Sending email to user {video.user_id}")
                user = session.get(User, video.user_id)
                if not user or not user.email:
                    logger.warning(f"User {video.user_id} not found or has no email. Cannot send completion email.")
                    return
                video_names = [v.title for v in group_videos if v.title]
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

    # --- main update ---

    async def update_database_status(self, session: Session, msg: ProgressMessage):
        try:
            if not msg.video_id or not msg.task_type:
                raise ValueError("video_id and task_type are required")
            statement = select(Video).where(Video.game_id == msg.video_id).with_for_update()
            video = session.exec(statement).first()
            if not video:
                logger.error(f"Video not found: {msg.video_id}")
                return
            current_progress = copy.deepcopy(video.video_processing_progress or self.default_progress)
            if msg.updated_video_meta:
                self._update_video_metadata(video, msg.updated_video_meta)
            self._update_progress_for_task(current_progress, msg.task_type, msg.progress)
            video.video_data_to_load = self._update_data_to_load_status(
                video.video_data_to_load, msg.task_type, msg.status, current_progress
            )
            video.video_processing_progress = current_progress
            status_dict = copy.deepcopy(self._initialize_status_dict(video.video_processing_status))
            if msg.status == TaskStatus.ERROR and msg.error:
                status_dict[msg.task_type] = f"Error {msg.error}"
                logger.info(f"Video {msg.video_id} processing failed for task {msg.task_type}: {msg.error}")
            else:
                status_dict[msg.task_type] = msg.status
            if self._is_processing_complete(video.video_data_to_load, current_progress, status_dict):
                has_skipped_tasks = any(
                    task['status'] == 'skipped'
                    for task in video.video_data_to_load
                    if task['type'] in ['data', 'mask']
                )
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
                if not video.video_upload_comp_dt:
                    video.video_upload_comp_dt = datetime.now()
                    logger.info(f"Video {msg.video_id} processing completed")
            elif any("Error" in v for v in status_dict.values() if v != status_dict.get("overall")):
                if status_dict.get("source_processing") and "Error" in status_dict.get("source_processing", ""):
                    status_dict["overall"] = "Error in source video processing"
                else:
                    status_dict["overall"] = "Error in processing"
            else:
                status_dict["overall"] = "Processing"
            video.video_processing_status = status_dict
            session.add(video)
            session.commit()
            session.refresh(video)
            if msg.status in (TaskStatus.FINISHED, TaskStatus.ERROR):
                try:
                    self.redis_client.expire(msg.video_id, 86400)
                except Exception:
                    pass
            
            
            # If the video just finished, check for group completion
            if video.video_upload_comp_dt and msg.status == TaskStatus.FINISHED:
                self._check_group_completion_and_send_email(session, video)
            logger.debug(f"Updated video {msg.video_id}: {msg.task_type} -> {msg.progress*100:.1f}% ({msg.status})")
        except Exception as e:
            logger.error(f"Error updating database status for {msg.video_id}: {str(e)}")
            session.rollback()
            raise


# =============================================================================
# Auto-clipping pipeline (action_segmentation, player_reid, …)
# =============================================================================

class AutoClippingProgressHandler(ProgressHandler):
    """
    Data-driven handler — derives completion from the video's own
    processing_status keys, so new tasks just need a DB entry, not code changes.
    """

    HANDLED_TASKS = {
        TaskType.ACTION_SEGMENTATION,
    }

    async def update_database_status(self, session: Session, msg: ProgressMessage):
        try:
            statement = select(Video).where(Video.game_id == msg.video_id).with_for_update()
            video = session.exec(statement).first()
            if not video:
                logger.error(f"Video not found: {msg.video_id}")
                return

            # --- progress ---
            progress_percent = max(0, min(100, round(msg.progress * 100)))
            current_progress = copy.deepcopy(video.video_processing_progress or {})
            current_progress[msg.task_type] = max(
                current_progress.get(msg.task_type, 0), progress_percent
            )
            video.video_processing_progress = current_progress

            # --- data_to_load ---
            updated_dtl = []
            for entry in (video.video_data_to_load or []):
                e = entry.copy()
                if e["type"] == msg.task_type and e["status"] != TaskStatus.FINISHED:
                    e["status"] = msg.status
                updated_dtl.append(e)
            video.video_data_to_load = updated_dtl

            # --- processing_status (data-driven completion check) ---
            status_dict = copy.deepcopy(video.video_processing_status or {})
            if msg.status == TaskStatus.ERROR and msg.error:
                status_dict[msg.task_type] = f"Error {msg.error}"
            else:
                status_dict[msg.task_type] = msg.status

            task_statuses = {k: v for k, v in status_dict.items() if k != "overall"}
            has_error = any(
                isinstance(v, str) and v.startswith("Error") for v in task_statuses.values()
            )
            all_done = all(
                v in (TaskStatus.FINISHED, TaskStatus.SKIPPED)
                for v in task_statuses.values()
            )

            if has_error:
                status_dict["overall"] = "Error in processing"
            elif all_done:
                status_dict["overall"] = "All completed"
                if not video.video_upload_comp_dt:
                    video.video_upload_comp_dt = datetime.now()
                    logger.info(f"Auto-clipping pipeline complete for {msg.video_id}")
            else:
                status_dict["overall"] = "Processing"

            video.video_processing_status = status_dict

            session.add(video)
            session.commit()
            session.refresh(video)
            logger.debug(f"Updated auto-clipping {msg.video_id}/{msg.task_type}: {progress_percent}% ({msg.status})")

        except Exception as e:
            logger.error(f"Error updating auto-clipping status for {msg.video_id}: {e}")
            session.rollback()
            raise


# =============================================================================
# Consumer — runs the Redis loop and dispatches to the right handler
# =============================================================================

class ProgressConsumer:
    def __init__(self):
        self.redis_client = self._init_redis()
        self.progress_queue = settings.VIDEO_PROGRESS_QUEUE
        self.handlers: List[ProgressHandler] = [
            VideoProcessingProgressHandler(redis_client=self.redis_client),
            AutoClippingProgressHandler(),
        ]

    def _init_redis(self) -> redis.StrictRedis:
        try:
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

    def _get_handler(self, task_type: str) -> Optional[ProgressHandler]:
        for h in self.handlers:
            if h.handles_task(task_type):
                return h
        return None

    async def _validate_and_parse_message(self, message_data: dict) -> ProgressMessage:
        try:
            return ProgressMessage(**message_data)
        except Exception as e:
            logger.error(f"Invalid message format: {e}")
            raise ValueError(f"Invalid message format: {e}")

    async def process_progress_message(self, message: dict) -> bool:
        session = None
        try:
            progress_msg = await self._validate_and_parse_message(message)
            handler = self._get_handler(progress_msg.task_type)
            if handler is None:
                logger.warning(f"No handler for task_type: {progress_msg.task_type}")
                return False

            session = Session(engine)
            await handler.update_database_status(session, progress_msg)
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
        retry_count = 0
        while True:
            try:
                processed = await self._process_queue_batch()
                if processed > 0:
                    logger.debug(f"Processed {processed} messages")
                    retry_count = 0
                await asyncio.sleep(0.1)
            except redis.RedisError as e:
                retry_count += 1
                logger.error(f"Redis error in progress consumer (attempt {retry_count}): {e}")
                if retry_count >= max_retries:
                    logger.critical(f"Max retries ({max_retries}) reached. Attempting to reconnect...")
                    try:
                        self.redis_client = self._init_redis()
                        # Update handlers that use redis
                        for h in self.handlers:
                            if h.redis_client is not None:
                                h.redis_client = self.redis_client
                        retry_count = 0
                        logger.info("Redis reconnection successful")
                    except Exception as reconnect_error:
                        logger.critical(f"Redis reconnection failed: {reconnect_error}")
                        await asyncio.sleep(30)
                else:
                    await asyncio.sleep(min(5 * retry_count, 30))
            except Exception as e:
                logger.error(f"Unexpected error in progress consumer: {e}")
                await asyncio.sleep(1)


# =============================================================================
# Backward-compatible module-level exports
# =============================================================================

_progress_consumer_instance = None

def get_progress_handler() -> ProgressConsumer:
    """Get or create the global progress consumer instance."""
    global _progress_consumer_instance
    if _progress_consumer_instance is None:
        _progress_consumer_instance = ProgressConsumer()
    return _progress_consumer_instance

# For backward compatibility
progress_handler = get_progress_handler()

async def start_progress_consumer():
    handler = get_progress_handler()
    await handler.start_progress_consumer()
