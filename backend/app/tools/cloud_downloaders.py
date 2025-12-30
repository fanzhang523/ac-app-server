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
    file_extension: Optional[str] = None  # Actual file extension (e.g., 'mov', 'mp4')
    blob_path: Optional[str] = None  # Actual blob path used for storage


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
    - Cookie-based authentication (required for most videos)
    
    Note: YouTube requires cookies to avoid bot detection in server environments.
    Set YOUTUBE_COOKIES_PATH in settings to point to a Netscape-format cookies.txt file.
    Export cookies using browser extensions like "Get cookies.txt" or yt-dlp's --cookies-from-browser.
    """
    
    def __init__(self, max_size_bytes: int = None, cookies_path: str = None):
        self.max_size_bytes = max_size_bytes or (settings.CLOUD_DOWNLOAD_MAX_SIZE_MB * 1024 * 1024)
        
        # Cookie file path for YouTube authentication
        self.cookies_path = cookies_path or getattr(settings, 'YOUTUBE_COOKIES_PATH', None)
        
        self.ydl_opts = {
            'format': 'best[ext=mp4][height<=1080]/best[ext=mp4]/best',
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
        }
        
        # Add cookies if configured
        if self.cookies_path and os.path.exists(self.cookies_path):
            self.ydl_opts['cookiefile'] = self.cookies_path
            logger.info(f"[YouTubeDownloader] Using cookies from: {self.cookies_path}")
    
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
            elif 'sign in' in error_msg or 'login' in error_msg or 'bot' in error_msg:
                raise ValueError("YouTube requires authentication. Please use a direct video URL or upload the file directly.")
            else:
                raise ValueError(f"Failed to get video info: {str(e)}")
    
    def download_to_blob(
        self,
        url: str,
        blob_path_prefix: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download YouTube video directly to Azure Blob Storage.
        
        Args:
            url: YouTube video URL
            blob_path_prefix: Destination path prefix in Azure (extension will be appended)
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size, duration, file_extension, blob_path
        """
        # First get video info to check size
        try:
            video_info = self.get_video_info(url)
            logger.info(f"[YouTube info retrieved] - title: {video_info.title}, duration: {video_info.duration}s, ext: {video_info.ext}")
            
            # Check size limit if we have an estimate
            if video_info.filesize and video_info.filesize > self.max_size_bytes:
                return DownloadResult(
                    success=False,
                    error=f"Video exceeds maximum size of {settings.CLOUD_DOWNLOAD_MAX_SIZE_MB}MB"
                )
                
        except ValueError as e:
            return DownloadResult(success=False, error=str(e))
        
        # Use the extension from video info (usually mp4)
        file_ext = video_info.ext.lower() if video_info.ext else 'mp4'
        blob_path = f"{blob_path_prefix}.{file_ext}"
        
        # Download to temp file, then upload to Azure
        # (yt-dlp doesn't support direct streaming to blob)
        temp_dir = tempfile.mkdtemp()
        temp_path = os.path.join(temp_dir, f'video.{file_ext}')
        
        downloaded_bytes = 0
        total_bytes = video_info.filesize or 0
        
        def yt_progress_hook(d):
            nonlocal downloaded_bytes, total_bytes
            if d['status'] == 'downloading':
                downloaded_bytes = d.get('downloaded_bytes', 0)
                total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate') or total_bytes
                
                if total_bytes > 0:
                    percentage = (downloaded_bytes / total_bytes) * 100
                    if progress_callback:
                        try:
                            progress_callback(downloaded_bytes, total_bytes, percentage)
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
            
            # Determine content type based on extension
            content_type_map = {
                'mp4': 'video/mp4',
                'webm': 'video/webm',
                'mkv': 'video/x-matroska',
            }
            content_type = content_type_map.get(file_ext, 'video/mp4')
            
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
                    content_settings=ContentSettings(content_type=content_type),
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
                filename=f"{video_info.title}.{file_ext}",
                size_bytes=actual_size,
                duration_seconds=video_info.duration,
                title=video_info.title,
                file_extension=file_ext,
                blob_path=blob_path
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
        blob_path_prefix: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download from Google Drive to Azure Blob Storage.
        
        Args:
            file_id: Google Drive file ID
            blob_path_prefix: Destination path prefix in Azure (extension will be appended)
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size, file_extension, blob_path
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
                    
                    # Extract real file extension
                    file_ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'mp4'
                    blob_path = f"{blob_path_prefix}.{file_ext}"
                    
                    logger.info(f"[Google Drive download started] - file_id: {file_id}, filename: {filename}, blob_path: {blob_path}")
                    
                    # Stream to Azure
                    blob_service_client = get_blob_service_client_account_key()
                    blob_client = blob_service_client.get_blob_client(
                        container=container_name,
                        blob=blob_path
                    )
                    
                    total_downloaded = 0
                    last_progress_report = 0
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
                            
                            # Report progress
                            if progress_callback and content_length > 0:
                                percentage = (total_downloaded / content_length) * 100
                                if percentage - last_progress_report >= 5 or percentage >= 100:
                                    try:
                                        progress_callback(total_downloaded, content_length, min(percentage, 100))
                                        last_progress_report = percentage
                                    except Exception as e:
                                        logger.warning(f"Progress callback error: {e}")
                    
                    # Determine content type based on extension
                    content_type_map = {
                        'mp4': 'video/mp4',
                        'mov': 'video/quicktime',
                        'avi': 'video/x-msvideo',
                        'mkv': 'video/x-matroska',
                        'webm': 'video/webm',
                    }
                    content_type = content_type_map.get(file_ext, 'video/mp4')
                    
                    # Upload combined data to Azure
                    blob_client.upload_blob(
                        b''.join(chunks),
                        overwrite=True,
                        content_settings=ContentSettings(content_type=content_type),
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
                        title=filename.rsplit('.', 1)[0] if '.' in filename else filename,
                        file_extension=file_ext,
                        blob_path=blob_path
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
        blob_path_prefix: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """
        Stream download from Dropbox to Azure Blob Storage.
        
        Args:
            url: Dropbox direct download URL (already converted with dl=1)
            blob_path_prefix: Destination path prefix in Azure (extension will be appended)
            container_name: Azure container name
            progress_callback: Optional callback(bytes_downloaded, total_bytes, percentage)
            
        Returns:
            DownloadResult with success status, filename, size, file_extension, blob_path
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
                    
                    # Extract real file extension
                    file_ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'mp4'
                    blob_path = f"{blob_path_prefix}.{file_ext}"
                    
                    logger.info(f"[Dropbox download started] - filename: {filename}, blob_path: {blob_path}")
                    
                    # Stream to Azure
                    blob_service_client = get_blob_service_client_account_key()
                    blob_client = blob_service_client.get_blob_client(
                        container=container_name,
                        blob=blob_path
                    )
                    
                    total_downloaded = 0
                    last_progress_report = 0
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
                            
                            # Report progress
                            if progress_callback and content_length > 0:
                                percentage = (total_downloaded / content_length) * 100
                                if percentage - last_progress_report >= 5 or percentage >= 100:
                                    try:
                                        progress_callback(total_downloaded, content_length, min(percentage, 100))
                                        last_progress_report = percentage
                                    except Exception as e:
                                        logger.warning(f"Progress callback error: {e}")
                    
                    # Determine content type based on extension
                    content_type_map = {
                        'mp4': 'video/mp4',
                        'mov': 'video/quicktime',
                        'avi': 'video/x-msvideo',
                        'mkv': 'video/x-matroska',
                        'webm': 'video/webm',
                    }
                    content_type = content_type_map.get(file_ext, 'video/mp4')
                    
                    # Upload combined data to Azure
                    blob_client.upload_blob(
                        b''.join(chunks),
                        overwrite=True,
                        content_settings=ContentSettings(content_type=content_type),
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
                        title=filename.rsplit('.', 1)[0] if '.' in filename else filename,
                        file_extension=file_ext,
                        blob_path=blob_path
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
