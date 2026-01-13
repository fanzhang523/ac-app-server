"""
Cloud Video Downloaders Module

Platform-specific downloaders for YouTube, Google Drive, and Dropbox.
Each downloader streams content directly to Azure Blob Storage with progress tracking.
"""

import asyncio
import tempfile
import os
from dataclasses import dataclass
from typing import Optional, Callable
from loguru import logger
import httpx
import yt_dlp

from app.core.config import settings
from app.tools.azure import get_blob_service_client_account_key
from azure.storage.blob import ContentSettings


@dataclass
class DownloadResult:
    """Result of a cloud download operation."""
    success: bool
    filename: Optional[str] = None
    size_bytes: Optional[int] = None
    duration_seconds: Optional[float] = None
    title: Optional[str] = None
    error: Optional[str] = None


@dataclass
class VideoInfo:
    """Video metadata from cloud platform."""
    title: str
    duration: Optional[float]  # seconds
    filesize: Optional[int]  # bytes (estimated)
    format_id: Optional[str]
    ext: str
    width: Optional[int]
    height: Optional[int]


class YouTubeDownloader:
    """
    Download videos from YouTube using yt-dlp with streaming to Azure.
    
    Supports:
    - Format selection (MP4, ≤1080p)
    - Size limit enforcement
    - Progress callback integration
    """
    
    def __init__(self, max_size_bytes: int = None):
        self.max_size_bytes = max_size_bytes or (settings.CLOUD_DOWNLOAD_MAX_SIZE_MB * 1024 * 1024)
        self.ydl_opts = {
            'format': 'best[ext=mp4][height<=1080]/best[ext=mp4]/best',
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
        }
    
    def get_video_info(self, url: str) -> VideoInfo:
        """
        Extract video metadata without downloading.
        
        Args:
            url: YouTube video URL
            
        Returns:
            VideoInfo with title, duration, estimated size, format details
            
        Raises:
            ValueError: If video is unavailable, private, or age-restricted
        """
        opts = {
            **self.ydl_opts,
            'skip_download': True,
        }
        
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                
                if not info:
                    raise ValueError("Video not found or unavailable")
                
                # Get the selected format info
                format_info = info.get('requested_formats', [{}])[0] if info.get('requested_formats') else info
                
                # Estimate filesize - yt-dlp may provide filesize or filesize_approx
                filesize = (
                    info.get('filesize') or 
                    info.get('filesize_approx') or 
                    format_info.get('filesize') or 
                    format_info.get('filesize_approx')
                )
                
                return VideoInfo(
                    title=info.get('title', 'Untitled'),
                    duration=info.get('duration'),
                    filesize=filesize,
                    format_id=format_info.get('format_id'),
                    ext=info.get('ext', 'mp4'),
                    width=format_info.get('width') or info.get('width'),
                    height=format_info.get('height') or info.get('height'),
                )
                
        except yt_dlp.utils.DownloadError as e:
            error_msg = str(e).lower()
            if 'private' in error_msg:
                raise ValueError("Video is private or age-restricted")
            elif 'unavailable' in error_msg or 'not available' in error_msg:
                raise ValueError("Video not found or unavailable")
            elif 'sign in' in error_msg or 'login' in error_msg:
                raise ValueError("Video requires authentication")
            else:
                raise ValueError(f"Failed to get video info: {str(e)}")
    
    def download_to_blob(
        self,
        url: str,
        blob_path: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download YouTube video directly to Azure Blob Storage.
        
        Args:
            url: YouTube video URL
            blob_path: Destination path in Azure Blob Storage
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size, duration
        """
        # First get video info to check size
        try:
            video_info = self.get_video_info(url)
            logger.info(f"[YouTube info retrieved] - title: {video_info.title}, duration: {video_info.duration}s")
            
            # Check size limit if we have an estimate
            if video_info.filesize and video_info.filesize > self.max_size_bytes:
                return DownloadResult(
                    success=False,
                    error=f"Video exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                )
                
        except ValueError as e:
            return DownloadResult(success=False, error=str(e))
        
        # Download to temp file, then upload to Azure
        # (yt-dlp doesn't support direct streaming to blob)
        temp_dir = tempfile.mkdtemp()
        temp_path = os.path.join(temp_dir, 'video.mp4')
        
        downloaded_bytes = 0
        total_bytes = video_info.filesize or 0
        last_milestone = 0  # Track last emitted milestone (0, 25, 50, 75)
        
        def yt_progress_hook(d):
            nonlocal downloaded_bytes, total_bytes, last_milestone
            if d['status'] == 'downloading':
                downloaded_bytes = d.get('downloaded_bytes', 0)
                total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate') or total_bytes
                
                if total_bytes > 0 and progress_callback:
                    percentage = (downloaded_bytes / total_bytes) * 100
                    # Only emit at 25%, 50%, 75% milestones to prevent event flooding
                    current_milestone = int(percentage // 25) * 25
                    if current_milestone > last_milestone and current_milestone < 100:
                        last_milestone = current_milestone
                        try:
                            progress_callback(downloaded_bytes, total_bytes, float(current_milestone))
                        except Exception as e:
                            logger.warning(f"Progress callback error: {e}")
        
        opts = {
            **self.ydl_opts,
            'outtmpl': temp_path,
            'progress_hooks': [yt_progress_hook],
        }
        
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                logger.info(f"[YouTube download started] - url: {url}")
                ydl.download([url])
            
            # Check actual file size
            actual_size = os.path.getsize(temp_path)
            if actual_size > self.max_size_bytes:
                os.remove(temp_path)
                os.rmdir(temp_dir)
                return DownloadResult(
                    success=False,
                    error=f"Video exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                )
            
            # Upload to Azure Blob Storage
            logger.info(f"[Uploading to Azure] - blob_path: {blob_path}, size: {actual_size}")
            blob_service_client = get_blob_service_client_account_key()
            blob_client = blob_service_client.get_blob_client(
                container=container_name,
                blob=blob_path
            )
            
            with open(temp_path, 'rb') as f:
                blob_client.upload_blob(
                    f,
                    overwrite=True,
                    content_settings=ContentSettings(content_type="video/mp4"),
                    max_concurrency=4
                )
            
            # Report 100% completion
            if progress_callback:
                try:
                    progress_callback(actual_size, actual_size, 100.0)
                except Exception as e:
                    logger.warning(f"Progress callback error on completion: {e}")
            
            logger.info(f"[YouTube download complete] - blob_path: {blob_path}")
            
            return DownloadResult(
                success=True,
                filename=f"{video_info.title}.mp4",
                size_bytes=actual_size,
                duration_seconds=video_info.duration,
                title=video_info.title
            )
            
        except yt_dlp.utils.DownloadError as e:
            logger.error(f"[YouTube download failed] - error: {str(e)}")
            return DownloadResult(success=False, error=f"Download failed: {str(e)}")
        except Exception as e:
            logger.error(f"[YouTube download failed] - error: {str(e)}")
            return DownloadResult(success=False, error=str(e))
        finally:
            # Cleanup temp files
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                if os.path.exists(temp_dir):
                    os.rmdir(temp_dir)
            except Exception as e:
                logger.warning(f"[YouTube cleanup failed] - temp_path: {temp_path}, error: {str(e)}")


class GoogleDriveDownloader:
    """
    Download videos from Google Drive public share links.
    
    Supports:
    - Public share links (file/d/ and open?id= formats)
    - Streaming download to Azure
    - Progress callback integration
    """
    
    def __init__(self, max_size_bytes: int = None):
        self.max_size_bytes = max_size_bytes or (settings.CLOUD_DOWNLOAD_MAX_SIZE_MB * 1024 * 1024)
        self.chunk_size = 4 * 1024 * 1024  # 4MB chunks
    
    def _get_download_url(self, file_id: str) -> str:
        """Convert file ID to direct download URL."""
        return f"https://drive.google.com/uc?export=download&id={file_id}&confirm=t"
    
    def download_to_blob(
        self,
        file_id: str,
        blob_path: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download from Google Drive to Azure Blob Storage.
        
        Args:
            file_id: Google Drive file ID
            blob_path: Destination path in Azure Blob Storage
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size
        """
        download_url = self._get_download_url(file_id)
        
        try:
            with httpx.Client(follow_redirects=True, timeout=30.0) as client:
                # Start streaming request
                with client.stream('GET', download_url) as response:
                    if response.status_code == 404:
                        return DownloadResult(
                            success=False,
                            error="File not found or not publicly accessible"
                        )
                    
                    response.raise_for_status()
                    
                    # Check content type
                    content_type = response.headers.get('content-type', '')
                    if 'text/html' in content_type:
                        # Google Drive may return HTML for large files or auth issues
                        return DownloadResult(
                            success=False,
                            error="File requires authentication or is too large for direct download"
                        )
                    
                    # Get content length
                    content_length = int(response.headers.get('content-length', 0))
                    if content_length > self.max_size_bytes:
                        return DownloadResult(
                            success=False,
                            error=f"File exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                        )
                    
                    # Extract filename from content-disposition
                    filename = 'video.mp4'
                    content_disposition = response.headers.get('content-disposition', '')
                    if 'filename=' in content_disposition:
                        for part in content_disposition.split(';'):
                            if 'filename=' in part:
                                filename = part.split('=')[1].strip().strip('"')
                                break
                    
                    logger.info(f"[Google Drive download started] - file_id: {file_id}, filename: {filename}")
                    
                    # Stream to Azure
                    blob_service_client = get_blob_service_client_account_key()
                    blob_client = blob_service_client.get_blob_client(
                        container=container_name,
                        blob=blob_path
                    )
                    
                    total_downloaded = 0
                    last_milestone = 0  # Track last emitted milestone (0, 25, 50, 75)
                    chunks = []
                    
                    for chunk in response.iter_bytes(chunk_size=self.chunk_size):
                        if chunk:
                            chunks.append(chunk)
                            total_downloaded += len(chunk)
                            
                            if total_downloaded > self.max_size_bytes:
                                return DownloadResult(
                                    success=False,
                                    error=f"File exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                                )
                            
                            # Report progress only at 25%, 50%, 75% milestones to prevent event flooding
                            if progress_callback and content_length > 0:
                                percentage = (total_downloaded / content_length) * 100
                                current_milestone = int(percentage // 25) * 25
                                if current_milestone > last_milestone and current_milestone < 100:
                                    last_milestone = current_milestone
                                    try:
                                        progress_callback(total_downloaded, content_length, float(current_milestone))
                                    except Exception as e:
                                        logger.warning(f"Progress callback error: {e}")
                    
                    # Upload combined data to Azure
                    blob_client.upload_blob(
                        b''.join(chunks),
                        overwrite=True,
                        content_settings=ContentSettings(content_type="video/mp4"),
                        max_concurrency=4
                    )
                    
                    # Report 100% completion
                    if progress_callback:
                        try:
                            progress_callback(total_downloaded, total_downloaded, 100.0)
                        except Exception as e:
                            logger.warning(f"Progress callback error on completion: {e}")
                    
                    logger.info(f"[Google Drive download complete] - blob_path: {blob_path}, size: {total_downloaded}")
                    
                    return DownloadResult(
                        success=True,
                        filename=filename,
                        size_bytes=total_downloaded,
                        title=filename.rsplit('.', 1)[0] if '.' in filename else filename
                    )
                    
        except httpx.HTTPStatusError as e:
            logger.error(f"[Google Drive download failed] - HTTP error: {e.response.status_code}")
            return DownloadResult(success=False, error=f"HTTP error: {e.response.status_code}")
        except httpx.RequestError as e:
            logger.error(f"[Google Drive download failed] - Request error: {str(e)}")
            return DownloadResult(success=False, error=f"Network error: {str(e)}")
        except Exception as e:
            logger.error(f"[Google Drive download failed] - error: {str(e)}")
            return DownloadResult(success=False, error=str(e))


class DropboxDownloader:
    """
    Download videos from Dropbox share links.
    
    Supports:
    - Share links (dropbox.com/s/ and dropbox.com/scl/fi/ formats)
    - Direct download URL conversion
    - Streaming download to Azure
    - Progress callback integration
    """
    
    def __init__(self, max_size_bytes: int = None):
        self.max_size_bytes = max_size_bytes or (settings.CLOUD_DOWNLOAD_MAX_SIZE_MB * 1024 * 1024)
        self.chunk_size = 4 * 1024 * 1024  # 4MB chunks
    
    def download_to_blob(
        self,
        url: str,
        blob_path: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download from Dropbox to Azure Blob Storage.
        
        Args:
            url: Dropbox direct download URL (already converted with dl=1)
            blob_path: Destination path in Azure Blob Storage
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size
        """
        try:
            with httpx.Client(follow_redirects=True, timeout=30.0) as client:
                # Start streaming request
                with client.stream('GET', url) as response:
                    if response.status_code == 404:
                        return DownloadResult(
                            success=False,
                            error="File not found or link has expired"
                        )
                    
                    response.raise_for_status()
                    
                    # Get content length
                    content_length = int(response.headers.get('content-length', 0))
                    if content_length > self.max_size_bytes:
                        return DownloadResult(
                            success=False,
                            error=f"File exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                        )
                    
                    # Extract filename from content-disposition or URL
                    filename = 'video.mp4'
                    content_disposition = response.headers.get('content-disposition', '')
                    if 'filename=' in content_disposition:
                        for part in content_disposition.split(';'):
                            if 'filename=' in part:
                                filename = part.split('=')[1].strip().strip('"')
                                break
                    else:
                        # Try to extract from URL path
                        from urllib.parse import urlparse, unquote
                        parsed = urlparse(url)
                        path_parts = parsed.path.split('/')
                        for part in reversed(path_parts):
                            if '.' in part:
                                filename = unquote(part)
                                break
                    
                    logger.info(f"[Dropbox download started] - filename: {filename}")
                    
                    # Stream to Azure
                    blob_service_client = get_blob_service_client_account_key()
                    blob_client = blob_service_client.get_blob_client(
                        container=container_name,
                        blob=blob_path
                    )
                    
                    total_downloaded = 0
                    last_milestone = 0  # Track last emitted milestone (0, 25, 50, 75)
                    chunks = []
                    
                    for chunk in response.iter_bytes(chunk_size=self.chunk_size):
                        if chunk:
                            chunks.append(chunk)
                            total_downloaded += len(chunk)
                            
                            if total_downloaded > self.max_size_bytes:
                                return DownloadResult(
                                    success=False,
                                    error=f"File exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                                )
                            
                            # Report progress only at 25%, 50%, 75% milestones to prevent event flooding
                            if progress_callback and content_length > 0:
                                percentage = (total_downloaded / content_length) * 100
                                current_milestone = int(percentage // 25) * 25
                                if current_milestone > last_milestone and current_milestone < 100:
                                    last_milestone = current_milestone
                                    try:
                                        progress_callback(total_downloaded, content_length, float(current_milestone))
                                    except Exception as e:
                                        logger.warning(f"Progress callback error: {e}")
                    
                    # Upload combined data to Azure
                    blob_client.upload_blob(
                        b''.join(chunks),
                        overwrite=True,
                        content_settings=ContentSettings(content_type="video/mp4"),
                        max_concurrency=4
                    )
                    
                    # Report 100% completion
                    if progress_callback:
                        try:
                            progress_callback(total_downloaded, total_downloaded, 100.0)
                        except Exception as e:
                            logger.warning(f"Progress callback error on completion: {e}")
                    
                    logger.info(f"[Dropbox download complete] - blob_path: {blob_path}, size: {total_downloaded}")
                    
                    return DownloadResult(
                        success=True,
                        filename=filename,
                        size_bytes=total_downloaded,
                        title=filename.rsplit('.', 1)[0] if '.' in filename else filename
                    )
                    
        except httpx.HTTPStatusError as e:
            logger.error(f"[Dropbox download failed] - HTTP error: {e.response.status_code}")
            return DownloadResult(success=False, error=f"HTTP error: {e.response.status_code}")
        except httpx.RequestError as e:
            logger.error(f"[Dropbox download failed] - Request error: {str(e)}")
            return DownloadResult(success=False, error=f"Network error: {str(e)}")
        except Exception as e:
            logger.error(f"[Dropbox download failed] - error: {str(e)}")
            return DownloadResult(success=False, error=str(e))


def get_downloader_for_platform(platform: str):
    """
    Factory function to get the appropriate downloader for a platform.
    
    Args:
        platform: Platform name ('youtube', 'google_drive', 'dropbox')
        
    Returns:
        Downloader instance for the platform
        
    Raises:
        ValueError: If platform is not supported
    """
    downloaders = {
        'youtube': YouTubeDownloader,
        'google_drive': GoogleDriveDownloader,
        'dropbox': DropboxDownloader,
    }
    
    if platform not in downloaders:
        raise ValueError(f"Unsupported platform: {platform}")
    
    return downloaders[platform]()


# =============================================================================
# YouTube Authenticated Downloader
# =============================================================================

@dataclass
class YouTubeStudioFallback:
    """Fallback data when automated download fails."""
    video_id: str
    studio_url: str
    title: str
    reason: str


@dataclass
class AuthenticatedDownloadResult(DownloadResult):
    """Extended result for authenticated downloads."""
    fallback: Optional[YouTubeStudioFallback] = None
    license_type: Optional[str] = None
    ownership_verified: Optional[bool] = None


class YouTubeAuthenticatedDownloader:
    """
    Enhanced YouTube downloader with PO token support and ownership verification.
    
    Features:
    - License detection (Creative Commons vs Standard)
    - Ownership verification via YouTube Data API
    - PO token integration for bot detection bypass
    - Fallback to YouTube Studio guide on failure
    
    **Validates: Requirements 6.1, 6.2, 6.3, 6.4**
    """
    
    def __init__(self, max_size_bytes: int = None):
        self.max_size_bytes = max_size_bytes or (settings.CLOUD_DOWNLOAD_MAX_SIZE_MB * 1024 * 1024)
        self.base_downloader = YouTubeDownloader(max_size_bytes)
    
    async def check_download_authorization(
        self,
        video_id: str,
        user_id: Optional[int] = None,
        session = None
    ) -> dict:
        """
        Check if download is authorized based on license and ownership.
        
        Args:
            video_id: YouTube video ID
            user_id: Optional user ID for ownership check
            session: Database session for ownership verification
            
        Returns:
            dict with keys:
                - authorized: bool
                - reason: str (why authorized or not)
                - license_type: str
                - requires_ownership: bool
                - ownership_verified: bool (if checked)
                
        **Validates: Requirements 3.2, 3.3, 4.1, 6.1**
        """
        from app.api.routes.youtube import get_video_info, verify_video_ownership
        
        # Get video info including license
        try:
            # We need to call the endpoint logic directly
            video_info = await self._get_video_license(video_id)
        except Exception as e:
            logger.error(f"[YouTube Auth] Failed to get video info: {e}")
            return {
                "authorized": False,
                "reason": f"Failed to check video: {str(e)}",
                "license_type": None,
                "requires_ownership": True,
                "ownership_verified": False
            }
        
        license_type = video_info.get("license", "youtube")
        is_creative_commons = license_type == "creativeCommon"
        
        # Creative Commons videos are always authorized
        if is_creative_commons:
            logger.info(f"[YouTube Auth] Video {video_id} is Creative Commons - authorized")
            return {
                "authorized": True,
                "reason": "Creative Commons license - download authorized",
                "license_type": license_type,
                "requires_ownership": False,
                "ownership_verified": False
            }
        
        # Standard license requires ownership verification
        if not user_id or not session:
            return {
                "authorized": False,
                "reason": "Standard license video requires ownership verification",
                "license_type": license_type,
                "requires_ownership": True,
                "ownership_verified": False
            }
        
        # Check ownership
        ownership_result = await self._verify_ownership(video_id, user_id, session)
        
        if ownership_result.get("is_owner"):
            logger.info(f"[YouTube Auth] Video {video_id} ownership verified for user {user_id}")
            return {
                "authorized": True,
                "reason": "Ownership verified - download authorized",
                "license_type": license_type,
                "requires_ownership": True,
                "ownership_verified": True
            }
        else:
            error = ownership_result.get("error", "You do not own this video")
            logger.info(f"[YouTube Auth] Video {video_id} ownership NOT verified: {error}")
            return {
                "authorized": False,
                "reason": error,
                "license_type": license_type,
                "requires_ownership": True,
                "ownership_verified": False
            }
    
    async def _get_video_license(self, video_id: str) -> dict:
        """Get video license info from YouTube Data API."""
        import httpx
        
        api_key = settings.YOUTUBE_API_KEY or settings.GOOGLE_CLIENT_ID
        if not api_key:
            raise ValueError("YouTube API key not configured")
        
        params = {
            "part": "snippet,status",
            "id": video_id,
            "key": api_key
        }
        
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params=params
            )
        
        if response.status_code != 200:
            raise ValueError(f"YouTube API error: {response.status_code}")
        
        data = response.json()
        items = data.get("items", [])
        
        if not items:
            raise ValueError("Video not found")
        
        video = items[0]
        snippet = video.get("snippet", {})
        status = video.get("status", {})
        
        return {
            "video_id": video_id,
            "title": snippet.get("title", "Unknown"),
            "channel_name": snippet.get("channelTitle", "Unknown"),
            "license": status.get("license", "youtube")
        }
    
    async def _verify_ownership(self, video_id: str, user_id: int, session) -> dict:
        """Verify video ownership for a user."""
        from sqlmodel import select
        from app.models import YouTubeConnection
        
        # Get user's YouTube connection
        connection = session.exec(
            select(YouTubeConnection).where(YouTubeConnection.user_id == user_id)
        ).first()
        
        if not connection:
            return {
                "is_owner": False,
                "error": "YouTube channel not connected. Please connect your YouTube channel first."
            }
        
        # Use the verify_video_ownership logic from youtube.py
        from app.api.routes.youtube import verify_video_ownership as verify_fn
        
        # Create a mock current_user object
        class MockUser:
            def __init__(self, id):
                self.id = id
        
        mock_user = MockUser(user_id)
        
        try:
            result = await verify_fn(video_id, session, mock_user)
            return {
                "is_owner": result.is_owner,
                "channel_name": result.channel_name,
                "error": result.error
            }
        except Exception as e:
            logger.error(f"[YouTube Auth] Ownership verification failed: {e}")
            return {
                "is_owner": False,
                "error": str(e)
            }
    
    async def download_with_auth(
        self,
        video_id: str,
        blob_path: str,
        container_name: str,
        user_id: Optional[int] = None,
        session = None,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> AuthenticatedDownloadResult:
        """
        Download YouTube video with authentication and authorization checks.
        
        Flow:
        1. Check license type
        2. If standard license, verify ownership
        3. Get PO token
        4. Attempt download with PO token
        5. On failure, provide YouTube Studio fallback
        
        Args:
            video_id: YouTube video ID
            blob_path: Destination path in Azure Blob Storage
            container_name: Azure container name
            user_id: User ID for ownership verification
            session: Database session
            progress_callback: Optional progress callback
            
        Returns:
            AuthenticatedDownloadResult with download status and fallback info
            
        **Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**
        """
        url = f"https://www.youtube.com/watch?v={video_id}"
        
        # Step 1: Check authorization
        auth_result = await self.check_download_authorization(video_id, user_id, session)
        
        if not auth_result["authorized"]:
            return AuthenticatedDownloadResult(
                success=False,
                error=auth_result["reason"],
                license_type=auth_result.get("license_type"),
                ownership_verified=auth_result.get("ownership_verified", False)
            )
        
        # Step 2: Get PO token (REQUIRED for production - cloud IPs are blocked without it)
        from app.tools.po_token_service import get_po_token_service
        
        po_token = None
        visitor_data = None
        
        try:
            logger.info(f"[YouTube Auth] Obtaining PO token for video {video_id}")
            po_service = get_po_token_service()
            token_data = await po_service.get_token()
            po_token = token_data.token
            visitor_data = token_data.visitor_data
            logger.info(f"[YouTube Auth] Successfully obtained PO token for download")
        except Exception as e:
            # PO token is REQUIRED - fail with fallback to YouTube Studio
            logger.error(f"[YouTube Auth] CRITICAL: Failed to obtain PO token after retries: {e}")
            logger.error(f"[YouTube Auth] Download cannot proceed without PO token - YouTube will block cloud IPs")
            
            # Get video title for fallback
            try:
                video_info = await self._get_video_license(video_id)
                title = video_info.get("title", "Unknown")
            except:
                title = "Unknown"
            
            return self._create_fallback_result(
                video_id=video_id,
                title=title,
                reason="Unable to download: YouTube bot protection is active. Please download manually from YouTube Studio.",
                auth_result=auth_result
            )
        
        # Step 3: Attempt download with PO token
        try:
            result = await self._download_with_po_token(
                url=url,
                blob_path=blob_path,
                container_name=container_name,
                po_token=po_token,
                visitor_data=visitor_data,
                progress_callback=progress_callback
            )
            
            if result.success:
                return AuthenticatedDownloadResult(
                    success=True,
                    filename=result.filename,
                    size_bytes=result.size_bytes,
                    duration_seconds=result.duration_seconds,
                    title=result.title,
                    license_type=auth_result.get("license_type"),
                    ownership_verified=auth_result.get("ownership_verified", False)
                )
            
            # Download failed - check if it's bot detection
            error_lower = (result.error or "").lower()
            is_bot_detection = any(term in error_lower for term in [
                "sign in", "bot", "captcha", "verify", "403", "forbidden"
            ])
            
            if is_bot_detection:
                logger.warning(f"[YouTube Auth] Bot detection triggered for video {video_id}: {result.error}")
                logger.info(f"[YouTube Auth] Invalidating PO token and providing fallback")
                # Invalidate PO token and provide fallback
                try:
                    await po_service.invalidate_token()
                    logger.info(f"[YouTube Auth] PO token invalidated successfully")
                except Exception as inv_err:
                    logger.warning(f"[YouTube Auth] Failed to invalidate PO token: {inv_err}")
                
                return self._create_fallback_result(
                    video_id=video_id,
                    title=result.title or "Unknown",
                    reason="YouTube requires manual download due to bot detection",
                    auth_result=auth_result
                )
            
            # Other error - log and return as-is
            logger.error(f"[YouTube Auth] Download failed for video {video_id}: {result.error}")
            return AuthenticatedDownloadResult(
                success=False,
                error=result.error,
                license_type=auth_result.get("license_type"),
                ownership_verified=auth_result.get("ownership_verified", False)
            )
            
        except Exception as e:
            logger.error(f"[YouTube Auth] Download failed: {e}")
            
            # Provide fallback if ownership was verified
            if auth_result.get("ownership_verified"):
                return self._create_fallback_result(
                    video_id=video_id,
                    title="Unknown",
                    reason=f"Download failed: {str(e)}",
                    auth_result=auth_result
                )
            
            return AuthenticatedDownloadResult(
                success=False,
                error=str(e),
                license_type=auth_result.get("license_type"),
                ownership_verified=auth_result.get("ownership_verified", False)
            )
    
    async def _download_with_po_token(
        self,
        url: str,
        blob_path: str,
        container_name: str,
        po_token: Optional[str],
        visitor_data: Optional[str],
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Download video using yt-dlp with PO token.
        
        Args:
            url: YouTube video URL
            blob_path: Destination blob path
            container_name: Azure container name
            po_token: PO token for authentication
            visitor_data: Visitor data for authentication
            progress_callback: Progress callback
            
        Returns:
            DownloadResult
        """
        import tempfile
        import os
        from azure.storage.blob import ContentSettings
        from app.tools.azure import get_blob_service_client_account_key
        
        # Build yt-dlp options with PO token
        ydl_opts = {
            'format': 'best[ext=mp4][height<=1080]/best[ext=mp4]/best',
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
        }
        
        # Add PO token if available
        if po_token and visitor_data:
            logger.info(f"[YouTube Auth] Configuring yt-dlp with PO token for multiple clients")
            # Provide PO token for multiple clients without restricting player_client
            # This lets yt-dlp use its default multi-client approach while having PO tokens available
            ydl_opts['extractor_args'] = {
                'youtube': {
                    'po_token': [
                        f'web.gvs+{po_token}',
                        f'mweb.gvs+{po_token}',
                        f'web_safari.gvs+{po_token}',
                    ],
                }
            }
            # Set visitor data as cookie
            ydl_opts['http_headers'] = {
                'X-Youtube-Identity-Token': visitor_data
            }
        else:
            logger.warning(f"[YouTube Auth] No PO token available - download may fail on cloud IPs")
        
        # Get video info first
        try:
            info_opts = {**ydl_opts, 'skip_download': True}
            with yt_dlp.YoutubeDL(info_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if not info:
                    return DownloadResult(success=False, error="Video not found")
                
                title = info.get('title', 'Untitled')
                duration = info.get('duration')
                filesize = info.get('filesize') or info.get('filesize_approx')
                
                if filesize and filesize > self.max_size_bytes:
                    return DownloadResult(
                        success=False,
                        error=f"Video exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB",
                        title=title
                    )
        except yt_dlp.utils.DownloadError as e:
            return DownloadResult(success=False, error=str(e))
        
        # Run the synchronous download in a thread pool executor
        # This allows the progress callback to properly emit socket events
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: self._sync_download_and_upload(
                url=url,
                blob_path=blob_path,
                container_name=container_name,
                ydl_opts=ydl_opts,
                title=title,
                duration=duration,
                filesize=filesize,
                progress_callback=progress_callback
            )
        )
        return result
    
    def _sync_download_and_upload(
        self,
        url: str,
        blob_path: str,
        container_name: str,
        ydl_opts: dict,
        title: str,
        duration: Optional[float],
        filesize: Optional[int],
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Synchronous download and upload - runs in thread pool executor.
        This allows progress callbacks to properly emit socket events.
        """
        import tempfile
        import os
        from azure.storage.blob import ContentSettings
        from app.tools.azure import get_blob_service_client_account_key
        
        logger.info(f"[YouTube Auth] _sync_download_and_upload started, progress_callback={'present' if progress_callback else 'None'}")
        
        # Download to temp file
        temp_dir = tempfile.mkdtemp()
        temp_path = os.path.join(temp_dir, 'video.mp4')
        
        downloaded_bytes = 0
        total_bytes = filesize or 0
        last_milestone = 0  # Track last emitted milestone (0, 25, 50, 75)
        
        def yt_progress_hook(d):
            nonlocal downloaded_bytes, total_bytes, last_milestone
            if d['status'] == 'downloading':
                downloaded_bytes = d.get('downloaded_bytes', 0)
                total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate') or total_bytes
                
                if total_bytes > 0 and progress_callback:
                    percentage = (downloaded_bytes / total_bytes) * 100
                    # Only emit at 25%, 50%, 75% milestones to prevent event flooding
                    current_milestone = int(percentage // 25) * 25
                    if current_milestone > last_milestone and current_milestone < 100:
                        last_milestone = current_milestone
                        logger.info(f"[YouTube Auth] Progress milestone: {current_milestone}% ({downloaded_bytes}/{total_bytes} bytes)")
                        try:
                            progress_callback(downloaded_bytes, total_bytes, float(current_milestone))
                            logger.info(f"[YouTube Auth] Progress callback completed for {current_milestone}%")
                        except Exception as e:
                            logger.warning(f"[YouTube Auth] Progress callback error: {e}")
        
        download_opts = {
            **ydl_opts,
            'outtmpl': temp_path,
            'progress_hooks': [yt_progress_hook],
        }
        
        try:
            with yt_dlp.YoutubeDL(download_opts) as ydl:
                logger.info(f"[YouTube Auth] Starting download: {url}")
                ydl.download([url])
            
            # Check actual file size
            actual_size = os.path.getsize(temp_path)
            if actual_size > self.max_size_bytes:
                return DownloadResult(
                    success=False,
                    error=f"Video exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB",
                    title=title
                )
            
            # Upload to Azure
            logger.info(f"[YouTube Auth] Uploading to Azure: {blob_path}")
            blob_service_client = get_blob_service_client_account_key()
            blob_client = blob_service_client.get_blob_client(
                container=container_name,
                blob=blob_path
            )
            
            with open(temp_path, 'rb') as f:
                blob_client.upload_blob(
                    f,
                    overwrite=True,
                    content_settings=ContentSettings(content_type="video/mp4"),
                    max_concurrency=4
                )
            
            if progress_callback:
                try:
                    progress_callback(actual_size, actual_size, 100.0)
                except:
                    pass
            
            logger.info(f"[YouTube Auth] Download complete: {blob_path}")
            
            return DownloadResult(
                success=True,
                filename=f"{title}.mp4",
                size_bytes=actual_size,
                duration_seconds=duration,
                title=title
            )
            
        except yt_dlp.utils.DownloadError as e:
            logger.error(f"[YouTube Auth] Download error: {e}")
            return DownloadResult(success=False, error=str(e), title=title)
        except Exception as e:
            logger.error(f"[YouTube Auth] Unexpected error: {e}")
            return DownloadResult(success=False, error=str(e), title=title)
        finally:
            # Cleanup
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                if os.path.exists(temp_dir):
                    os.rmdir(temp_dir)
            except:
                pass
    
    def _create_fallback_result(
        self,
        video_id: str,
        title: str,
        reason: str,
        auth_result: dict
    ) -> AuthenticatedDownloadResult:
        """
        Create a fallback result with YouTube Studio link.
        
        **Validates: Requirements 6.5, 7.1, 7.3**
        """
        studio_url = f"https://studio.youtube.com/video/{video_id}/edit"
        
        fallback = YouTubeStudioFallback(
            video_id=video_id,
            studio_url=studio_url,
            title=title,
            reason=reason
        )
        
        return AuthenticatedDownloadResult(
            success=False,
            error=reason,
            fallback=fallback,
            license_type=auth_result.get("license_type"),
            ownership_verified=auth_result.get("ownership_verified", False)
        )
