"""
URL Detection Module for Cloud Video Downloads

Detects cloud platform type from URLs and extracts platform-specific identifiers.
Supports YouTube, Google Drive, Dropbox, and direct video URLs.
"""

import re
from enum import Enum
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, parse_qs

from app.core.config import settings


class CloudPlatform(Enum):
    """Supported cloud platforms for video download."""
    YOUTUBE = "youtube"
    GOOGLE_DRIVE = "google_drive"
    DROPBOX = "dropbox"
    DIRECT = "direct"
    UNSUPPORTED = "unsupported"


@dataclass
class URLDetectionResult:
    """Result of URL platform detection."""
    platform: CloudPlatform
    video_id: Optional[str]  # Platform-specific ID (YouTube video ID, Drive file ID, etc.)
    original_url: str
    pattern_matched: Optional[str] = None
    direct_download_url: Optional[str] = None  # For Dropbox converted URLs


def extract_youtube_id(url: str) -> Optional[str]:
    """
    Extract YouTube video ID from various URL formats.
    
    Supported formats:
    - https://www.youtube.com/watch?v=VIDEO_ID
    - https://youtu.be/VIDEO_ID
    - https://youtube.com/shorts/VIDEO_ID
    - https://www.youtube.com/embed/VIDEO_ID
    - https://youtube.com/watch?v=VIDEO_ID&list=PLAYLIST_ID
    
    Returns:
        Video ID string or None if not found.
    """
    if not url:
        return None
    
    # Pattern for youtu.be short URLs
    short_pattern = r'youtu\.be/([a-zA-Z0-9_-]{11})'
    match = re.search(short_pattern, url)
    if match:
        return match.group(1)
    
    # Pattern for youtube.com/shorts/
    shorts_pattern = r'youtube\.com/shorts/([a-zA-Z0-9_-]{11})'
    match = re.search(shorts_pattern, url)
    if match:
        return match.group(1)
    
    # Pattern for youtube.com/embed/
    embed_pattern = r'youtube\.com/embed/([a-zA-Z0-9_-]{11})'
    match = re.search(embed_pattern, url)
    if match:
        return match.group(1)
    
    # Pattern for youtube.com/watch?v=
    parsed = urlparse(url)
    if 'youtube.com' in parsed.netloc:
        query_params = parse_qs(parsed.query)
        video_id = query_params.get('v', [None])[0]
        if video_id and len(video_id) == 11:
            return video_id
    
    return None


def extract_gdrive_id(url: str) -> Optional[str]:
    """
    Extract Google Drive file ID from share URL.
    
    Supported formats:
    - https://drive.google.com/file/d/FILE_ID/view
    - https://drive.google.com/file/d/FILE_ID/view?usp=sharing
    - https://drive.google.com/open?id=FILE_ID
    - https://drive.google.com/uc?id=FILE_ID&export=download
    
    Returns:
        File ID string or None if not found.
    """
    if not url:
        return None
    
    # Pattern for /file/d/FILE_ID/
    file_pattern = r'drive\.google\.com/file/d/([a-zA-Z0-9_-]+)'
    match = re.search(file_pattern, url)
    if match:
        return match.group(1)
    
    # Pattern for ?id=FILE_ID or &id=FILE_ID
    parsed = urlparse(url)
    if 'drive.google.com' in parsed.netloc:
        query_params = parse_qs(parsed.query)
        file_id = query_params.get('id', [None])[0]
        if file_id:
            return file_id
    
    return None


def convert_dropbox_url(url: str) -> str:
    """
    Convert Dropbox share URL to direct download URL.
    
    Converts:
    - https://www.dropbox.com/s/SHARE_ID/file.mp4?dl=0
    - https://www.dropbox.com/scl/fi/SHARE_ID/file.mp4?...
    
    To direct download URL with dl=1 parameter.
    
    Returns:
        Direct download URL string.
    """
    if not url:
        return url
    
    parsed = urlparse(url)
    
    # Handle dl.dropboxusercontent.com URLs (already direct)
    if 'dl.dropboxusercontent.com' in parsed.netloc:
        return url
    
    # Convert dropbox.com URLs
    if 'dropbox.com' in parsed.netloc:
        # Replace dl=0 with dl=1, or add dl=1 if not present
        if 'dl=0' in url:
            return url.replace('dl=0', 'dl=1')
        elif 'dl=1' in url:
            return url
        elif '?' in url:
            return url + '&dl=1'
        else:
            return url + '?dl=1'
    
    return url


def detect_platform(url: str) -> URLDetectionResult:
    """
    Detect the cloud platform from a URL using configurable regex patterns.
    
    Uses patterns from settings for platform detection:
    - YOUTUBE_URL_PATTERNS
    - GDRIVE_URL_PATTERNS
    - DROPBOX_URL_PATTERNS
    
    Falls back to DIRECT for non-cloud URLs, UNSUPPORTED for invalid URLs.
    
    Returns:
        URLDetectionResult with platform type and extracted video ID.
    """
    if not url or not isinstance(url, str):
        return URLDetectionResult(
            platform=CloudPlatform.UNSUPPORTED,
            video_id=None,
            original_url=url or "",
            pattern_matched=None
        )
    
    url = url.strip()
    
    # Validate URL format
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return URLDetectionResult(
                platform=CloudPlatform.UNSUPPORTED,
                video_id=None,
                original_url=url,
                pattern_matched=None
            )
    except Exception:
        return URLDetectionResult(
            platform=CloudPlatform.UNSUPPORTED,
            video_id=None,
            original_url=url,
            pattern_matched=None
        )
    
    # Check YouTube patterns
    youtube_pattern = settings.YOUTUBE_URL_PATTERNS
    if re.search(youtube_pattern, url, re.IGNORECASE):
        video_id = extract_youtube_id(url)
        return URLDetectionResult(
            platform=CloudPlatform.YOUTUBE,
            video_id=video_id,
            original_url=url,
            pattern_matched=youtube_pattern
        )
    
    # Check Google Drive patterns
    gdrive_pattern = settings.GDRIVE_URL_PATTERNS
    if re.search(gdrive_pattern, url, re.IGNORECASE):
        file_id = extract_gdrive_id(url)
        return URLDetectionResult(
            platform=CloudPlatform.GOOGLE_DRIVE,
            video_id=file_id,
            original_url=url,
            pattern_matched=gdrive_pattern
        )
    
    # Check Dropbox patterns
    dropbox_pattern = settings.DROPBOX_URL_PATTERNS
    if re.search(dropbox_pattern, url, re.IGNORECASE):
        direct_url = convert_dropbox_url(url)
        return URLDetectionResult(
            platform=CloudPlatform.DROPBOX,
            video_id=None,  # Dropbox doesn't have a simple ID
            original_url=url,
            pattern_matched=dropbox_pattern,
            direct_download_url=direct_url
        )
    
    # Check if it's a direct video URL (ends with video extension or has video content-type hint)
    video_extensions = ('.mp4', '.mov', '.avi', '.mkv', '.webm', '.m4v')
    parsed_path = parsed.path.lower()
    if any(parsed_path.endswith(ext) for ext in video_extensions):
        return URLDetectionResult(
            platform=CloudPlatform.DIRECT,
            video_id=None,
            original_url=url,
            pattern_matched="direct_video_extension"
        )
    
    # Default to DIRECT for any other valid URL (let the download attempt determine if it's valid)
    return URLDetectionResult(
        platform=CloudPlatform.DIRECT,
        video_id=None,
        original_url=url,
        pattern_matched="fallback_direct"
    )
