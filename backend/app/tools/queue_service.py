import time
from loguru import logger
from app.tools.progress_handler import progress_handler
from app.core.config import settings
from typing import Dict, Optional


QUEUE_POSITION_PREFIX = "queue_position:"
QUEUE_LENGTH_PREFIX = "queue_length:"

RABBITMQ_PRE_CHECK_QUEUE = settings.RABBITMQ_PRE_CHECK_QUEUE
RABBITMQ_ENCODE_VIDEO_QUEUE = settings.RABBITMQ_ENCODE_VIDEO_QUEUE
RABBITMQ_TRACKING_QUEUE = settings.RABBITMQ_TRACKING_QUEUE
RABBITMQ_SEGMENTATION_QUEUE = settings.RABBITMQ_SEGMENTATION_QUEUE

task_queue_mapping = {
    'encode_video': RABBITMQ_ENCODE_VIDEO_QUEUE,
    'tracking': RABBITMQ_TRACKING_QUEUE,
    'segmentation': RABBITMQ_SEGMENTATION_QUEUE
}

redis_client = progress_handler.redis_client

class QueueService:
    def __init__(self, redis_client):
        self.redis = redis_client
        self.POSITION_PREFIX = "queue_position:"
        self.LENGTH_PREFIX = "queue_length:"
        
    
    def get_task_id(self, queue_name: str, video_id: str) -> str:
        """Get task id from Redis kv store"""
        task_id = self.redis.hget(video_id, f"{queue_name}_task_id")
        return task_id
    

    def update_position(self, queue_name: str, task_id: str, action: str, priority: int) -> Optional[int]:
        """Maintain priority-based queue position"""
        queue_key = f"{self.POSITION_PREFIX}{queue_name}"
        length_key = f"{self.LENGTH_PREFIX}{queue_name}"
        
        if action == "add":
            score = float(f"{priority}.{int(time.time()*1000)}")
            self.redis.zadd(queue_key, {task_id: score})
            self.redis.incr(length_key)
            return self.redis.zrank(queue_key, task_id)
        elif action == "remove":
            self.redis.zrem(queue_key, task_id)
            self.redis.decr(length_key)
            if self.redis.zcard(queue_key) == 0:
                self.redis.delete(queue_key, length_key)

    def get_queue_info(self, queue_name: Optional[str] = None) -> Dict:
        """Get queue information"""
        valid_queues = [
            RABBITMQ_PRE_CHECK_QUEUE,
            RABBITMQ_ENCODE_VIDEO_QUEUE,
            RABBITMQ_TRACKING_QUEUE,
            RABBITMQ_SEGMENTATION_QUEUE
        ]
        
        queue_info = {}
        queues_to_check = [queue_name] if queue_name else valid_queues
        
        for queue in queues_to_check:
            queue_key = f"{self.POSITION_PREFIX}{queue}"
            length_key = f"{self.LENGTH_PREFIX}{queue}"
            
            # Get all tasks with their scores
            tasks = self.redis.zrange(queue_key, 0, -1, withscores=True)
            
            queue_data = {
                "length": self.redis.get(length_key) or 0,
                "tasks": [
                    {
                        "task_id": task_id.decode('utf-8'),
                        "priority": int(float(score)),
                        "position": idx
                    }
                    for idx, (task_id, score) in enumerate(tasks)
                ]
            }
            queue_info[queue] = queue_data
        
        return queue_info
    
    def get_task_position(self, task_name, task_id):
        """Get task position from Redis priority queue"""
        queue_name = task_queue_mapping[task_name]
        queue_key = f"{self.POSITION_PREFIX}{queue_name}"
        try:
            # Get position in sorted set
            position = self.redis.zrank(queue_key, task_id)
            return position if position is not None else float('inf')
        except Exception as e:
            logger.error(f"Error getting queue position: {str(e)}")
            return float('inf')
        
    def reset_queue(self, queue_name=None):
        """Reset a specific queue or all queues by removing position tracking in Redis"""
        valid_queues = [
            RABBITMQ_PRE_CHECK_QUEUE,
            RABBITMQ_ENCODE_VIDEO_QUEUE,
            RABBITMQ_TRACKING_QUEUE,
            RABBITMQ_SEGMENTATION_QUEUE
        ]
        
        if queue_name:
            queue_key = f"{self.POSITION_PREFIX}{queue_name}"
            length_key = f"{self.LENGTH_PREFIX}{queue_name}"
            self.redis.delete(queue_key, length_key)
            logger.info(f"Queue {queue_name} has been reset")
        else:
            for queue in valid_queues:
                queue_key = f"{self.POSITION_PREFIX}{queue}"
                length_key = f"{self.LENGTH_PREFIX}{queue}"
                self.redis.delete(queue_key, length_key)
            logger.info("All queues have been reset")


queue_service = QueueService(redis_client)
