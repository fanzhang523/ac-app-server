"""Utility functions and constants for video upload functionality."""

import uuid
from datetime import datetime
from typing import List, Dict

from app.models import ProcessingStatus


# Player limits by sport type
PLAYER_LIMIT_BY_SPORT = {
    'basketball': 10,
    'soccer': 22,
    'volleyball': 12,
    'lacrosse': 20,
}


def generate_video_id() -> str:
    """Generate a unique video ID with date prefix."""
    date = datetime.now().strftime("%m%d%y")
    return f"{date}-{uuid.uuid4()}"


def get_player_limit(sports_type: str) -> int:
    """Get player limit for a given sport type."""
    return PLAYER_LIMIT_BY_SPORT.get(sports_type, 10)


def get_video_data_to_load(skip_processing: bool) -> List[Dict[str, any]]:
    """
    Generate video_data_to_load structure based on processing mode.
    
    Args:
        skip_processing: If True, data and mask will be marked as SKIPPED
        
    Returns:
        List of video data load configurations
    """
    if skip_processing:
        return [
            {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "sprite", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value},
            {"type": "data", "required": False, "status": ProcessingStatus.SKIPPED.value},
            {"type": "mask", "required": False, "status": ProcessingStatus.SKIPPED.value}
        ]
    else:
        return [
            {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "sprite", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value},
            {"type": "data", "required": False, "status": ProcessingStatus.PENDING.value},
            {"type": "mask", "required": False, "status": ProcessingStatus.PENDING.value}
        ]


def get_video_processing_status(skip_processing: bool) -> Dict[str, str]:
    """
    Generate video_processing_status structure based on processing mode.
    
    Args:
        skip_processing: If True, AI processing tasks will be marked as skipped
        
    Returns:
        Dictionary of processing status for each task
    """
    if skip_processing:
        return {
            "encode_video": "starting",
            "tracking": "skipped",
            "detection": "skipped",
            "segmentation": "skipped",
            "data_post_processing": "skipped",
            "overall": "Transcoding started (AI processing skipped)"
        }
    else:
        return {
            "encode_video": "starting",
            "tracking": "pending",
            "detection": "pending",
            "segmentation": "pending",
            "data_post_processing": "pending",
            "overall": "Transcoding started"
        }


def get_source_video_data_to_load() -> List[Dict[str, any]]:
    """
    Get video_data_to_load for source videos (all processing skipped).
    Source videos are not processed directly; only their clips are.
    
    Returns:
        List of video data load configurations with all items skipped
    """
    return [
        {"type": "video", "required": False, "status": ProcessingStatus.SKIPPED.value},
        {"type": "sprite", "required": False, "status": ProcessingStatus.SKIPPED.value},
        {"type": "webvtt", "required": False, "status": ProcessingStatus.SKIPPED.value},
        {"type": "thumbnail", "required": False, "status": ProcessingStatus.SKIPPED.value},
        {"type": "data", "required": False, "status": ProcessingStatus.SKIPPED.value},
        {"type": "mask", "required": False, "status": ProcessingStatus.SKIPPED.value}
    ]


def get_source_video_processing_status() -> Dict[str, str]:
    """
    Get video_processing_status for source videos (all processing skipped).
    Source videos are not processed directly; only their clips are.
    
    Returns:
        Dictionary of processing status with all tasks skipped
    """
    return {
        "encode_video": "skipped",
        "tracking": "skipped",
        "detection": "skipped",
        "segmentation": "skipped",
        "data_post_processing": "skipped",
        "overall": "Source video - clips processed separately"
    }

