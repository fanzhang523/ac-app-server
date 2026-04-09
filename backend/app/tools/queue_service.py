import time
from loguru import logger
from app.tools.progress_handler import get_progress_handler
from app.core.config import settings
from typing import Dict, Optional, List, Tuple
from enum import Enum
import redis


class QueueType(str, Enum):
    """Enum for different queue types"""
    PRE_CHECK = "pre_check"
    ENCODE_VIDEO = "encode_video"
    TRACKING = "tracking"
    SEGMENTATION = "segmentation"
    DETECTION = "detection"
    DATA_POST_PROCESSING = "data_post_processing"
    ACTION_SEGMENTATION = "action_segmentation"

class QueueConfig:
    """Configuration for queue settings"""
    POSITION_PREFIX = "queue_position:"
    
    # Queue name mappings
    QUEUE_NAMES = {
        QueueType.PRE_CHECK: settings.RABBITMQ_PRE_CHECK_QUEUE,
        QueueType.ENCODE_VIDEO: settings.RABBITMQ_ENCODE_VIDEO_QUEUE,
        QueueType.TRACKING: settings.RABBITMQ_TRACKING_QUEUE,
        QueueType.SEGMENTATION: settings.RABBITMQ_SEGMENTATION_QUEUE,
        QueueType.DETECTION: settings.RABBITMQ_DETECTION_QUEUE,
        QueueType.DATA_POST_PROCESSING: settings.RABBITMQ_DATA_POST_PROCESSING_QUEUE,
        QueueType.ACTION_SEGMENTATION: settings.RABBITMQ_ACTION_SEGMENTATION_QUEUE,
    }
    
    # Task to queue mapping
    TASK_QUEUE_MAPPING = {
        'encode_video': QUEUE_NAMES[QueueType.ENCODE_VIDEO],
        'tracking': QUEUE_NAMES[QueueType.TRACKING],
        'segmentation': QUEUE_NAMES[QueueType.SEGMENTATION],
        'detection': QUEUE_NAMES[QueueType.DETECTION],
        'data_post_processing': QUEUE_NAMES[QueueType.DATA_POST_PROCESSING],
        'action_segmentation': QUEUE_NAMES[QueueType.ACTION_SEGMENTATION],
    }
    
    @classmethod
    def get_all_queues(cls) -> List[str]:
        """Get list of all valid queue names"""
        return list(cls.QUEUE_NAMES.values())

class QueueService:
    """Service for managing task queues with improved error handling and Redis integration"""
    
    def __init__(self):
        self._progress_handler = get_progress_handler()
        self.config = QueueConfig()
    
    @property
    def redis_client(self) -> redis.StrictRedis:
        """Get Redis client from progress handler"""
        return self._progress_handler.redis_client
    
    def get_task_id(self, task_name: str, video_id: str) -> Optional[str]:
        """Get task id from Redis kv store with error handling"""
        try:
            task_id = self.redis_client.hget(video_id, f"{task_name}_task_id")
            return task_id.decode('utf-8') if task_id else None
        except redis.RedisError as e:
            logger.error(f"Redis error getting task ID for {task_name}/{video_id}: {e}")
            return None
        except Exception as e:
            logger.error(f"Error getting task ID for {task_name}/{video_id}: {e}")
            return None


    def get_queue_info(self, queue_name: Optional[str] = None) -> Dict:
        """Get comprehensive queue information with error handling"""
        try:
            valid_queues = self.config.get_all_queues()
            queues_to_check = [queue_name] if queue_name and queue_name in valid_queues else valid_queues
            
            queue_info = {}
            
            for queue in queues_to_check:
                try:
                    queue_data = self._get_single_queue_info(queue)
                    queue_info[queue] = queue_data
                except Exception as e:
                    logger.error(f"Error getting info for queue {queue}: {e}")
                    queue_info[queue] = {
                        "length": 0,
                        "tasks": [],
                        "error": str(e)
                    }
            
            return queue_info
            
        except Exception as e:
            logger.error(f"Error in get_queue_info: {e}")
            return {}
    
    def _get_single_queue_info(self, queue: str) -> Dict:
        """Get information for a single queue"""
        queue_key = f"{self.config.POSITION_PREFIX}{queue}"
        
        # Get all tasks with their scores
        tasks = self.redis_client.zrange(queue_key, 0, -1, withscores=True)
        queue_length = self.redis_client.zcard(queue_key)
        
        task_list = []
        for idx, (task_id, score) in enumerate(tasks):
            try:
                # Decode priority and enqueue time from composite score
                # score = -priority * BASE + mills
                BASE = 10_000_000_000_000
                raw_score = int(score)
                decoded_priority = int(((-raw_score) + BASE - 1) // BASE)
                enqueued_ms = int(raw_score + decoded_priority * BASE)

                task_list.append({
                    "task_id": task_id.decode('utf-8') if isinstance(task_id, bytes) else str(task_id),
                    "priority": decoded_priority,
                    "position": idx,
                    "enqueued_ms": enqueued_ms
                })
            except (ValueError, UnicodeDecodeError) as e:
                logger.warning(f"Error processing task in queue {queue}: {e}")
        
        return {
            "length": queue_length,
            "tasks": task_list,
            "queue_key": queue_key
        }
    
    def get_task_position(self, task_name: str, task_id: str) -> int:
        """Get task position from Redis priority queue with improved error handling"""
        try:
            # Validate task name
            if task_name not in self.config.TASK_QUEUE_MAPPING:
                logger.error(f"Invalid task name: {task_name}")
                return float('inf')
            
            queue_name = self.config.TASK_QUEUE_MAPPING[task_name]
            queue_key = f"{self.config.POSITION_PREFIX}{queue_name}"
            
            # Get position in sorted set (0-based)
            position = self.redis_client.zrank(queue_key, task_id)
            
            if position is not None:
                logger.debug(f"Task {task_id} is at position {position} in {task_name} queue")
                return position
            else:
                logger.warning(f"Task {task_id} not found in {task_name} queue")
                return float('inf')
                
        except redis.RedisError as e:
            logger.error(f"Redis error getting queue position for {task_name}/{task_id}: {e}")
            return float('inf')
        except Exception as e:
            logger.error(f"Error getting queue position for {task_name}/{task_id}: {e}")
            return float('inf')
        
    def reset_queue(self, queue_name: Optional[str] = None) -> bool:
        """Reset specific queue or all queues with improved error handling"""
        try:
            valid_queues = self.config.get_all_queues()
            
            if queue_name:
                if queue_name not in valid_queues:
                    logger.error(f"Invalid queue name: {queue_name}")
                    return False
                
                return self._reset_single_queue(queue_name)
            else:
                # Reset all queues
                success_count = 0
                for queue in valid_queues:
                    if self._reset_single_queue(queue):
                        success_count += 1
                
                logger.info(f"Reset {success_count}/{len(valid_queues)} queues successfully")
                return success_count == len(valid_queues)
                
        except Exception as e:
            logger.error(f"Error in reset_queue: {e}")
            return False
    
    def _reset_single_queue(self, queue_name: str) -> bool:
        """Reset a single queue"""
        try:
            queue_key = f"{self.config.POSITION_PREFIX}{queue_name}"
            deleted_count = self.redis_client.delete(queue_key)
            
            if deleted_count > 0:
                logger.info(f"Queue {queue_name} reset successfully (removed {deleted_count} keys)")
            else:
                logger.info(f"Queue {queue_name} was already empty")
            
            return True
            
        except redis.RedisError as e:
            logger.error(f"Redis error resetting queue {queue_name}: {e}")
            return False
        except Exception as e:
            logger.error(f"Error resetting queue {queue_name}: {e}")
            return False
    
    def get_queue_stats(self) -> Dict:
        """Get comprehensive statistics for all queues"""
        try:
            stats = {
                "timestamp": time.time(),
                "queues": {},
                "total_tasks": 0
            }
            
            queue_info = self.get_queue_info()
            
            for queue_name, info in queue_info.items():
                queue_stats = {
                    "length": info.get("length", 0),
                    "tasks_count": len(info.get("tasks", [])),
                    "has_error": "error" in info
                }
                
                if not queue_stats["has_error"]:
                    tasks = info.get("tasks", [])
                    if tasks:
                        priorities = [task["priority"] for task in tasks]
                        queue_stats.update({
                            "min_priority": min(priorities),
                            "max_priority": max(priorities),
                            "avg_priority": sum(priorities) / len(priorities)
                        })
                
                stats["queues"][queue_name] = queue_stats
                stats["total_tasks"] += queue_stats["length"]
            
            return stats
            
        except Exception as e:
            logger.error(f"Error getting queue stats: {e}")
            return {
                "timestamp": time.time(),
                "error": str(e),
                "queues": {},
                "total_tasks": 0
            }


# Global service instance using singleton pattern
_queue_service_instance = None

def get_queue_service() -> QueueService:
    """Get or create the global queue service instance"""
    global _queue_service_instance
    if _queue_service_instance is None:
        _queue_service_instance = QueueService()
    return _queue_service_instance

# For backward compatibility
queue_service = get_queue_service()
