"""
Cloud Video Downloaders Module

Platform-specific downloaders for YouTube, Google Drive, and Dropbox.
Each downloader streams content directly to Azure Blob Storage with progress tracking.
"""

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
        self.content_type_map = {
            'mp4': 'video/mp4',
            'mov': 'video/quicktime',
            'avi': 'video/x-msvideo',
            'mkv': 'video/x-matroska',
            'webm': 'video/webm',
        }
    
    def _get_download_url(self, file_id: str) -> str:
        """Convert file ID to direct download URL."""
        return f"https://drive.google.com/uc?export=download&id={file_id}&confirm=t"
    
    def _get_usercontent_download_url(self, file_id: str) -> str:
        """Get the new Google Drive usercontent download URL for large files."""
        return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
    
    def _extract_form_params(self, html_content: str) -> Optional[dict]:
        """Extract form parameters from Google Drive warning page."""
        import re
        
        params = {}
        
        # Extract form action URL
        action_match = re.search(r'<form[^>]*action="([^"]+)"', html_content)
        if action_match:
            params['action_url'] = action_match.group(1)
        
        # Extract all hidden input fields
        input_pattern = r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"'
        for match in re.finditer(input_pattern, html_content):
            params[match.group(1)] = match.group(2)
        
        # Also try value before name pattern
        input_pattern2 = r'<input[^>]*value="([^"]*)"[^>]*name="([^"]+)"'
        for match in re.finditer(input_pattern2, html_content):
            params[match.group(2)] = match.group(1)
        
        return params if params else None
    
    def _check_requires_auth(self, html_content: str) -> bool:
        """Check if the HTML response indicates authentication is required."""
        auth_indicators = [
            'Sign in',
            'accounts.google.com',
            'You need permission',
            'Request access',
            'not authorized',
        ]
        return any(indicator in html_content for indicator in auth_indicators)
    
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
            blob_path_prefix: Destination path prefix in Azure Blob Storage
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
                        # Google Drive returned HTML - could be auth page or large file warning
                        html_content = response.read().decode('utf-8', errors='ignore')
                        
                        # Check if it requires authentication
                        if self._check_requires_auth(html_content):
                            return DownloadResult(
                                success=False,
                                error="File requires authentication. Please ensure the file sharing is set to 'Anyone with the link can view'"
                            )
                        
                        # Check if this is a virus scan warning page (large file)
                        if 'Virus scan warning' in html_content or 'download-form' in html_content:
                            return self._download_from_usercontent(
                                file_id, html_content, blob_path_prefix, 
                                container_name, progress_callback
                            )
                        
                        # Could not determine the issue
                        return DownloadResult(
                            success=False,
                            error="File is not accessible. Please ensure the file sharing is set to 'Anyone with the link can view'"
                        )
                    
                    # Successfully got the file content
                    return self._stream_to_blob(
                        response, file_id, blob_path_prefix, container_name, progress_callback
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
    
    def _download_from_usercontent(
        self,
        file_id: str,
        html_content: str,
        blob_path_prefix: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """Download large files using the new drive.usercontent.google.com URL."""
        
        # Extract form parameters from the warning page
        form_params = self._extract_form_params(html_content)
        
        # Build the download URL - use usercontent domain
        download_url = self._get_usercontent_download_url(file_id)
        
        # Add any extracted form parameters
        if form_params:
            import urllib.parse
            # Filter out action_url and build query params
            query_params = {k: v for k, v in form_params.items() if k != 'action_url' and v}
            if query_params:
                download_url = f"{download_url}&{urllib.parse.urlencode(query_params)}"
        
        try:
            # Use longer timeout for large files and add browser-like headers
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': '*/*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Referer': 'https://drive.google.com/',
            }
            
            with httpx.Client(follow_redirects=True, timeout=120.0, headers=headers) as client:
                with client.stream('GET', download_url) as response:
                    response.raise_for_status()
                    
                    content_type = response.headers.get('content-type', '')
                    if 'text/html' in content_type:
                        html_response = response.read().decode('utf-8', errors='ignore')
                        
                        if self._check_requires_auth(html_response):
                            return DownloadResult(
                                success=False,
                                error="File requires authentication. Please ensure the file sharing is set to 'Anyone with the link can view'"
                            )
                        
                        return DownloadResult(
                            success=False,
                            error="Unable to download file. Google Drive returned an unexpected response."
                        )
                    
                    return self._stream_to_blob(
                        response, file_id, blob_path_prefix, container_name, progress_callback
                    )
        except Exception as e:
            logger.error(f"[Google Drive download failed] - error: {str(e)}")
            return DownloadResult(success=False, error=str(e))
    
    def _stream_to_blob(
        self,
        response,
        file_id: str,
        blob_path_prefix: str,
        container_name: str,
        progress_callback: Optional[Callable[[int, int, float], None]] = None
    ) -> DownloadResult:
        """Stream response content to Azure Blob Storage."""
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

        file_ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'mp4'
        blob_path = f"{blob_path_prefix}.{file_ext}"
        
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
        
        # Determine content type based on extension
        blob_content_type = self.content_type_map.get(file_ext, 'video/mp4')
        # Upload combined data to Azure
        blob_client.upload_blob(
            b''.join(chunks),
            overwrite=True,
            content_settings=ContentSettings(content_type=blob_content_type),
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
        self.content_type_map = {
            'mp4': 'video/mp4',
            'mov': 'video/quicktime',
            'avi': 'video/x-msvideo',
            'mkv': 'video/x-matroska',
            'webm': 'video/webm',
        }
    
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
            blob_path_prefix: Destination path prefix in Azure Blob Storage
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

                    file_ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'mp4'
                    blob_path = f"{blob_path_prefix}.{file_ext}"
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
                    
                    # Determine content type based on extension
                    blob_content_type = self.content_type_map.get(file_ext, 'video/mp4')
                    # Upload combined data to Azure
                    blob_client.upload_blob(
                        b''.join(chunks),
                        overwrite=True,
                        content_settings=ContentSettings(content_type=blob_content_type),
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
        platform: Platform name ('google_drive', 'dropbox')
        
    Returns:
        Downloader instance for the platform
        
    Raises:
        ValueError: If platform is not supported
    """
    downloaders = {
        'google_drive': GoogleDriveDownloader,
        'dropbox': DropboxDownloader,
    }
    
    if platform not in downloaders:
        raise ValueError(f"Unsupported platform: {platform}")
    
    return downloaders[platform]()
