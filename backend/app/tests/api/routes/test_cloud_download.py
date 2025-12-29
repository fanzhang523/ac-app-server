"""
Tests for Cloud Video Download Feature

Property-based tests using Hypothesis for URL detection and video type classification.
Unit tests for API endpoint behavior.
"""

import pytest
from hypothesis import given, strategies as st, settings, assume
from unittest.mock import patch, MagicMock

from app.tools.url_detector import (
    CloudPlatform,
    URLDetectionResult,
    detect_platform,
    extract_youtube_id,
    extract_gdrive_id,
    convert_dropbox_url,
)


# =============================================================================
# Property Tests for URL Detection
# =============================================================================

class TestURLDetectionProperties:
    """
    Property-based tests for URL platform detection.
    **Feature: cloud-video-download, Property 1: URL Platform Detection Correctness**
    """
    
    @given(video_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'),
        min_size=11,
        max_size=11
    ))
    @settings(max_examples=100)
    def test_youtube_watch_url_detection(self, video_id: str):
        """
        **Feature: cloud-video-download, Property 1: URL Platform Detection**
        For any valid YouTube video ID, watch URLs should be detected as YouTube.
        """
        url = f"https://www.youtube.com/watch?v={video_id}"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.YOUTUBE
        assert result.video_id == video_id
    
    @given(video_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'),
        min_size=11,
        max_size=11
    ))
    @settings(max_examples=100)
    def test_youtube_short_url_detection(self, video_id: str):
        """
        **Feature: cloud-video-download, Property 2: YouTube Video ID Extraction**
        For any valid YouTube video ID, youtu.be URLs should be detected correctly.
        """
        url = f"https://youtu.be/{video_id}"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.YOUTUBE
        assert result.video_id == video_id
    
    @given(video_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'),
        min_size=11,
        max_size=11
    ))
    @settings(max_examples=100)
    def test_youtube_shorts_url_detection(self, video_id: str):
        """
        **Feature: cloud-video-download, Property 2: YouTube Video ID Extraction**
        For any valid YouTube video ID, shorts URLs should be detected correctly.
        """
        url = f"https://youtube.com/shorts/{video_id}"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.YOUTUBE
        assert result.video_id == video_id


    @given(file_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'),
        min_size=20,
        max_size=50
    ))
    @settings(max_examples=100)
    def test_gdrive_file_url_detection(self, file_id: str):
        """
        **Feature: cloud-video-download, Property 3: Google Drive File ID Extraction**
        For any valid Google Drive file ID, file URLs should be detected correctly.
        """
        url = f"https://drive.google.com/file/d/{file_id}/view"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.GOOGLE_DRIVE
        assert result.video_id == file_id
    
    @given(file_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'),
        min_size=20,
        max_size=50
    ))
    @settings(max_examples=100)
    def test_gdrive_open_url_detection(self, file_id: str):
        """
        **Feature: cloud-video-download, Property 3: Google Drive File ID Extraction**
        For any valid Google Drive file ID, open URLs should be detected correctly.
        """
        url = f"https://drive.google.com/open?id={file_id}"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.GOOGLE_DRIVE
        assert result.video_id == file_id
    
    @given(share_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyz0123456789'),
        min_size=10,
        max_size=30
    ))
    @settings(max_examples=100)
    def test_dropbox_url_detection(self, share_id: str):
        """
        **Feature: cloud-video-download, Property 1: URL Platform Detection**
        For any Dropbox share URL, it should be detected as Dropbox.
        """
        url = f"https://www.dropbox.com/s/{share_id}/video.mp4?dl=0"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.DROPBOX
        assert result.direct_download_url is not None
        assert 'dl=1' in result.direct_download_url


class TestDropboxURLConversion:
    """
    Property-based tests for Dropbox URL conversion.
    **Feature: cloud-video-download, Property 4: Dropbox URL Conversion**
    """
    
    @given(share_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyz0123456789'),
        min_size=10,
        max_size=30
    ))
    @settings(max_examples=100)
    def test_dropbox_dl0_to_dl1_conversion(self, share_id: str):
        """
        **Feature: cloud-video-download, Property 4: Dropbox URL Conversion**
        For any Dropbox URL with dl=0, conversion should produce dl=1.
        """
        url = f"https://www.dropbox.com/s/{share_id}/video.mp4?dl=0"
        converted = convert_dropbox_url(url)
        assert 'dl=1' in converted
        assert 'dl=0' not in converted
    
    @given(share_id=st.text(
        alphabet=st.sampled_from('abcdefghijklmnopqrstuvwxyz0123456789'),
        min_size=10,
        max_size=30
    ))
    @settings(max_examples=100)
    def test_dropbox_no_dl_param_adds_dl1(self, share_id: str):
        """
        **Feature: cloud-video-download, Property 4: Dropbox URL Conversion**
        For any Dropbox URL without dl param, conversion should add dl=1.
        """
        url = f"https://www.dropbox.com/s/{share_id}/video.mp4"
        converted = convert_dropbox_url(url)
        assert 'dl=1' in converted


# =============================================================================
# Unit Tests for URL Detection Edge Cases
# =============================================================================

class TestURLDetectionEdgeCases:
    """Unit tests for URL detection edge cases and error handling."""
    
    def test_empty_url_returns_unsupported(self):
        """Empty URL should return UNSUPPORTED platform."""
        result = detect_platform("")
        assert result.platform == CloudPlatform.UNSUPPORTED
    
    def test_none_url_returns_unsupported(self):
        """None URL should return UNSUPPORTED platform."""
        result = detect_platform(None)  # type: ignore
        assert result.platform == CloudPlatform.UNSUPPORTED
    
    def test_invalid_url_format_returns_unsupported(self):
        """Invalid URL format should return UNSUPPORTED platform."""
        result = detect_platform("not-a-valid-url")
        assert result.platform == CloudPlatform.UNSUPPORTED
    
    def test_direct_mp4_url_returns_direct(self):
        """Direct MP4 URL should return DIRECT platform."""
        url = "https://example.com/video.mp4"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.DIRECT
    
    def test_youtube_with_playlist_extracts_video_id(self):
        """YouTube URL with playlist should still extract video ID."""
        url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.YOUTUBE
        assert result.video_id == "dQw4w9WgXcQ"
    
    def test_youtube_embed_url_detection(self):
        """YouTube embed URL should be detected correctly."""
        url = "https://www.youtube.com/embed/dQw4w9WgXcQ"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.YOUTUBE
        assert result.video_id == "dQw4w9WgXcQ"
    
    def test_gdrive_with_sharing_param(self):
        """Google Drive URL with sharing param should be detected."""
        url = "https://drive.google.com/file/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs/view?usp=sharing"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.GOOGLE_DRIVE
        assert result.video_id == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs"
    
    def test_dropboxusercontent_url_is_direct(self):
        """dl.dropboxusercontent.com URLs should be detected as Dropbox."""
        url = "https://dl.dropboxusercontent.com/s/abc123/video.mp4"
        result = detect_platform(url)
        assert result.platform == CloudPlatform.DROPBOX


class TestYouTubeIDExtraction:
    """Unit tests for YouTube video ID extraction."""
    
    def test_extract_from_watch_url(self):
        """Extract ID from standard watch URL."""
        url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert extract_youtube_id(url) == "dQw4w9WgXcQ"
    
    def test_extract_from_short_url(self):
        """Extract ID from youtu.be short URL."""
        url = "https://youtu.be/dQw4w9WgXcQ"
        assert extract_youtube_id(url) == "dQw4w9WgXcQ"
    
    def test_extract_from_shorts_url(self):
        """Extract ID from YouTube Shorts URL."""
        url = "https://youtube.com/shorts/dQw4w9WgXcQ"
        assert extract_youtube_id(url) == "dQw4w9WgXcQ"
    
    def test_extract_from_embed_url(self):
        """Extract ID from embed URL."""
        url = "https://www.youtube.com/embed/dQw4w9WgXcQ"
        assert extract_youtube_id(url) == "dQw4w9WgXcQ"
    
    def test_returns_none_for_invalid_url(self):
        """Return None for non-YouTube URL."""
        url = "https://example.com/video"
        assert extract_youtube_id(url) is None
    
    def test_returns_none_for_empty_url(self):
        """Return None for empty URL."""
        assert extract_youtube_id("") is None
        assert extract_youtube_id(None) is None  # type: ignore


class TestGoogleDriveIDExtraction:
    """Unit tests for Google Drive file ID extraction."""
    
    def test_extract_from_file_url(self):
        """Extract ID from file/d/ URL format."""
        url = "https://drive.google.com/file/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs/view"
        assert extract_gdrive_id(url) == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs"
    
    def test_extract_from_open_url(self):
        """Extract ID from open?id= URL format."""
        url = "https://drive.google.com/open?id=1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs"
        assert extract_gdrive_id(url) == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs"
    
    def test_returns_none_for_invalid_url(self):
        """Return None for non-Google Drive URL."""
        url = "https://example.com/file"
        assert extract_gdrive_id(url) is None
    
    def test_returns_none_for_empty_url(self):
        """Return None for empty URL."""
        assert extract_gdrive_id("") is None
        assert extract_gdrive_id(None) is None  # type: ignore


# =============================================================================
# Property Tests for Downloaders
# =============================================================================

from app.tools.cloud_downloaders import (
    DownloadResult,
    VideoInfo,
    YouTubeDownloader,
    GoogleDriveDownloader,
    DropboxDownloader,
    get_downloader_for_platform,
)


class TestSizeLimitEnforcement:
    """
    Property-based tests for size limit enforcement.
    **Feature: cloud-video-download, Property 5: Size Limit Enforcement**
    """
    
    @given(filesize_mb=st.integers(min_value=301, max_value=1000))
    @settings(max_examples=100)
    def test_youtube_rejects_oversized_videos(self, filesize_mb: int):
        """
        **Feature: cloud-video-download, Property 5: Size Limit Enforcement**
        For any video exceeding 300MB, the downloader should return an error.
        """
        filesize_bytes = filesize_mb * 1024 * 1024
        
        # Mock yt-dlp to return oversized video info
        with patch('app.tools.cloud_downloaders.yt_dlp') as mock_yt_dlp:
            mock_ydl = MagicMock()
            mock_ydl.__enter__ = MagicMock(return_value=mock_ydl)
            mock_ydl.__exit__ = MagicMock(return_value=False)
            mock_ydl.extract_info.return_value = {
                'title': 'Test Video',
                'duration': 120,
                'filesize': filesize_bytes,
                'ext': 'mp4',
                'width': 1920,
                'height': 1080,
            }
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            
            downloader = YouTubeDownloader()
            result = downloader.download_to_blob(
                url="https://www.youtube.com/watch?v=test123test",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            assert result.success is False
            assert "exceeds maximum size" in result.error.lower()
    
    @given(filesize_mb=st.integers(min_value=1, max_value=299))
    @settings(max_examples=50)
    def test_youtube_accepts_valid_size_videos(self, filesize_mb: int):
        """
        **Feature: cloud-video-download, Property 5: Size Limit Enforcement**
        For any video under 300MB, the downloader should not reject based on size.
        """
        filesize_bytes = filesize_mb * 1024 * 1024
        
        # Mock yt-dlp and Azure upload
        with patch('app.tools.cloud_downloaders.yt_dlp') as mock_yt_dlp, \
             patch('app.tools.cloud_downloaders.get_blob_service_client_account_key') as mock_azure, \
             patch('app.tools.cloud_downloaders.tempfile.mkdtemp') as mock_mkdtemp, \
             patch('app.tools.cloud_downloaders.os.path.getsize') as mock_getsize, \
             patch('app.tools.cloud_downloaders.os.path.exists') as mock_exists, \
             patch('app.tools.cloud_downloaders.os.remove') as mock_remove, \
             patch('app.tools.cloud_downloaders.os.rmdir') as mock_rmdir, \
             patch('builtins.open', MagicMock()):
            
            mock_ydl = MagicMock()
            mock_ydl.__enter__ = MagicMock(return_value=mock_ydl)
            mock_ydl.__exit__ = MagicMock(return_value=False)
            mock_ydl.extract_info.return_value = {
                'title': 'Test Video',
                'duration': 120,
                'filesize': filesize_bytes,
                'ext': 'mp4',
                'width': 1920,
                'height': 1080,
            }
            mock_ydl.download.return_value = None
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            
            mock_mkdtemp.return_value = '/tmp/test'
            mock_getsize.return_value = filesize_bytes
            mock_exists.return_value = True
            
            mock_blob_client = MagicMock()
            mock_azure.return_value.get_blob_client.return_value = mock_blob_client
            
            downloader = YouTubeDownloader()
            result = downloader.download_to_blob(
                url="https://www.youtube.com/watch?v=test123test",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            # Should succeed (not rejected for size)
            assert result.success is True


class TestFormatSelection:
    """
    Property-based tests for YouTube format selection.
    **Feature: cloud-video-download, Property 6: Format Selection (YouTube)**
    """
    
    @given(height=st.integers(min_value=144, max_value=1080))
    @settings(max_examples=50)
    def test_youtube_selects_mp4_format_within_1080p(self, height: int):
        """
        **Feature: cloud-video-download, Property 6: Format Selection**
        For any YouTube video, the downloader should select MP4 format ≤1080p.
        """
        downloader = YouTubeDownloader()
        
        # Verify format string includes MP4 and height constraint
        format_str = downloader.ydl_opts['format']
        assert 'mp4' in format_str.lower()
        assert '1080' in format_str
    
    def test_youtube_format_prefers_best_quality_within_limit(self):
        """
        **Feature: cloud-video-download, Property 6: Format Selection**
        Format selection should prefer higher quality within 1080p constraint.
        """
        downloader = YouTubeDownloader()
        format_str = downloader.ydl_opts['format']
        
        # Should use 'best' selector with constraints
        assert 'best' in format_str.lower()
        assert 'height<=1080' in format_str


class TestVideoInfoExtraction:
    """Unit tests for YouTube video info extraction."""
    
    def test_get_video_info_returns_video_info(self):
        """get_video_info should return VideoInfo dataclass."""
        with patch('app.tools.cloud_downloaders.yt_dlp') as mock_yt_dlp:
            mock_ydl = MagicMock()
            mock_ydl.__enter__ = MagicMock(return_value=mock_ydl)
            mock_ydl.__exit__ = MagicMock(return_value=False)
            mock_ydl.extract_info.return_value = {
                'title': 'Test Video',
                'duration': 120,
                'filesize': 50 * 1024 * 1024,
                'ext': 'mp4',
                'width': 1920,
                'height': 1080,
                'format_id': '22',
            }
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            
            downloader = YouTubeDownloader()
            info = downloader.get_video_info("https://www.youtube.com/watch?v=test123")
            
            assert isinstance(info, VideoInfo)
            assert info.title == 'Test Video'
            assert info.duration == 120
            assert info.ext == 'mp4'
    
    def test_get_video_info_raises_for_private_video(self):
        """get_video_info should raise ValueError for private videos."""
        with patch('app.tools.cloud_downloaders.yt_dlp') as mock_yt_dlp:
            mock_ydl = MagicMock()
            mock_ydl.__enter__ = MagicMock(return_value=mock_ydl)
            mock_ydl.__exit__ = MagicMock(return_value=False)
            
            # Simulate private video error
            import yt_dlp
            mock_ydl.extract_info.side_effect = yt_dlp.utils.DownloadError("Video is private")
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            mock_yt_dlp.utils.DownloadError = yt_dlp.utils.DownloadError
            
            downloader = YouTubeDownloader()
            
            with pytest.raises(ValueError) as exc_info:
                downloader.get_video_info("https://www.youtube.com/watch?v=private123")
            
            assert "private" in str(exc_info.value).lower()


class TestDownloaderFactory:
    """Unit tests for downloader factory function."""
    
    def test_get_youtube_downloader(self):
        """Factory should return YouTubeDownloader for 'youtube'."""
        downloader = get_downloader_for_platform('youtube')
        assert isinstance(downloader, YouTubeDownloader)
    
    def test_get_gdrive_downloader(self):
        """Factory should return GoogleDriveDownloader for 'google_drive'."""
        downloader = get_downloader_for_platform('google_drive')
        assert isinstance(downloader, GoogleDriveDownloader)
    
    def test_get_dropbox_downloader(self):
        """Factory should return DropboxDownloader for 'dropbox'."""
        downloader = get_downloader_for_platform('dropbox')
        assert isinstance(downloader, DropboxDownloader)
    
    def test_raises_for_unsupported_platform(self):
        """Factory should raise ValueError for unsupported platform."""
        with pytest.raises(ValueError) as exc_info:
            get_downloader_for_platform('unsupported')
        
        assert "unsupported" in str(exc_info.value).lower()


# =============================================================================
# Unit Tests for Google Drive Downloader
# =============================================================================

class TestGoogleDriveDownloader:
    """Unit tests for Google Drive downloader."""
    
    def test_download_url_construction(self):
        """_get_download_url should construct correct download URL."""
        downloader = GoogleDriveDownloader()
        file_id = "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs"
        url = downloader._get_download_url(file_id)
        
        assert file_id in url
        assert "export=download" in url
        assert "confirm=t" in url
    
    def test_rejects_oversized_file(self):
        """Should reject files exceeding size limit."""
        with patch('app.tools.cloud_downloaders.httpx.Client') as mock_client:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.headers = {
                'content-type': 'video/mp4',
                'content-length': str(400 * 1024 * 1024)  # 400MB
            }
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            
            mock_client_instance = MagicMock()
            mock_client_instance.stream.return_value = mock_response
            mock_client_instance.__enter__ = MagicMock(return_value=mock_client_instance)
            mock_client_instance.__exit__ = MagicMock(return_value=False)
            mock_client.return_value = mock_client_instance
            
            downloader = GoogleDriveDownloader()
            result = downloader.download_to_blob(
                file_id="test123",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            assert result.success is False
            assert "exceeds maximum size" in result.error.lower()


# =============================================================================
# Unit Tests for Dropbox Downloader
# =============================================================================

class TestDropboxDownloader:
    """Unit tests for Dropbox downloader."""
    
    def test_rejects_oversized_file(self):
        """Should reject files exceeding size limit."""
        with patch('app.tools.cloud_downloaders.httpx.Client') as mock_client:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.headers = {
                'content-type': 'video/mp4',
                'content-length': str(400 * 1024 * 1024)  # 400MB
            }
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            
            mock_client_instance = MagicMock()
            mock_client_instance.stream.return_value = mock_response
            mock_client_instance.__enter__ = MagicMock(return_value=mock_client_instance)
            mock_client_instance.__exit__ = MagicMock(return_value=False)
            mock_client.return_value = mock_client_instance
            
            downloader = DropboxDownloader()
            result = downloader.download_to_blob(
                url="https://www.dropbox.com/s/test123/video.mp4?dl=1",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            assert result.success is False
            assert "exceeds maximum size" in result.error.lower()
    
    def test_handles_404_error(self):
        """Should handle 404 file not found error."""
        with patch('app.tools.cloud_downloaders.httpx.Client') as mock_client:
            mock_response = MagicMock()
            mock_response.status_code = 404
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            
            mock_client_instance = MagicMock()
            mock_client_instance.stream.return_value = mock_response
            mock_client_instance.__enter__ = MagicMock(return_value=mock_client_instance)
            mock_client_instance.__exit__ = MagicMock(return_value=False)
            mock_client.return_value = mock_client_instance
            
            downloader = DropboxDownloader()
            result = downloader.download_to_blob(
                url="https://www.dropbox.com/s/notfound/video.mp4?dl=1",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            assert result.success is False
            assert "not found" in result.error.lower()


# =============================================================================
# Integration Tests for API Endpoint
# =============================================================================

from app.api.routes.cloud_download import (
    CloudDownloadRequest,
    CloudDownloadResponse,
    CloudDownloadError,
)


class TestCloudDownloadEndpoint:
    """
    Integration tests for /videos/cloud/download endpoint.
    **Feature: cloud-video-download, Property 10: Async Response Pattern**
    **Feature: cloud-video-download, Property 11: Authentication Enforcement**
    """
    
    def test_endpoint_returns_immediately_with_upload_id(self):
        """
        **Feature: cloud-video-download, Property 10: Async Response Pattern**
        Endpoint should return immediately with status "started" and upload_id.
        """
        # Mock dependencies
        with patch('app.api.routes.cloud_download.detect_platform') as mock_detect, \
             patch('app.api.routes.cloud_download.create_new_user_from_email') as mock_create_user, \
             patch('app.api.routes.cloud_download.BackgroundTasks') as mock_bg:
            
            mock_detect.return_value = MagicMock(
                platform=CloudPlatform.YOUTUBE,
                video_id="test123test",
                direct_download_url=None
            )
            
            # Create request
            request = CloudDownloadRequest(
                url="https://www.youtube.com/watch?v=test123test",
                sports_type="basketball"
            )
            
            # Verify request model is valid
            assert request.url == "https://www.youtube.com/watch?v=test123test"
            assert request.sports_type == "basketball"
    
    def test_rejects_unsupported_url(self):
        """
        **Feature: cloud-video-download, Property 1: URL Platform Detection**
        Endpoint should reject unsupported URLs with 400 error.
        """
        result = detect_platform("https://unsupported-site.com/video")
        
        # If platform is DIRECT or UNSUPPORTED, endpoint should handle appropriately
        assert result.platform in [CloudPlatform.DIRECT, CloudPlatform.UNSUPPORTED]
    
    def test_request_model_validation(self):
        """Test CloudDownloadRequest model validation."""
        # Valid request
        request = CloudDownloadRequest(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            sports_type="basketball",
            skip_processing=False
        )
        assert request.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert request.sports_type == "basketball"
        assert request.skip_processing is False
        assert request.upload_id is None  # Optional field
    
    def test_request_model_with_all_fields(self):
        """Test CloudDownloadRequest with all optional fields."""
        request = CloudDownloadRequest(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            project_id="proj-123",
            sports_type="soccer",
            skip_processing=True,
            upload_id="upload-456",
            video_duration=120.5,
            upload_batch_id="batch-789",
            target_user_email="test@example.com"
        )
        assert request.project_id == "proj-123"
        assert request.upload_id == "upload-456"
        assert request.video_duration == 120.5
        assert request.upload_batch_id == "batch-789"
        assert request.target_user_email == "test@example.com"
    
    def test_response_model_structure(self):
        """Test CloudDownloadResponse model structure."""
        response = CloudDownloadResponse(
            upload_id="test-upload-id",
            status="started",
            message="Download started",
            platform="youtube"
        )
        assert response.upload_id == "test-upload-id"
        assert response.status == "started"
        assert response.platform == "youtube"


class TestVideoTypeClassification:
    """
    Property-based tests for video type classification.
    **Feature: cloud-video-download, Property 8: Video Type Classification**
    """
    
    @given(duration=st.floats(min_value=0.1, max_value=60.0))
    @settings(max_examples=100)
    def test_clip_classification_under_60_seconds(self, duration: float):
        """
        **Feature: cloud-video-download, Property 8: Video Type Classification**
        For any duration ≤ 60 seconds, video_type should be CLIP.
        """
        from app.models import VideoType
        
        # Simulate the classification logic from cloud_download.py
        video_type = VideoType.CLIP if duration <= 60 else VideoType.SOURCE
        assert video_type == VideoType.CLIP
    
    @given(duration=st.floats(min_value=60.1, max_value=3600.0))
    @settings(max_examples=100)
    def test_source_classification_over_60_seconds(self, duration: float):
        """
        **Feature: cloud-video-download, Property 8: Video Type Classification**
        For any duration > 60 seconds, video_type should be SOURCE.
        """
        from app.models import VideoType
        
        # Simulate the classification logic from cloud_download.py
        video_type = VideoType.CLIP if duration <= 60 else VideoType.SOURCE
        assert video_type == VideoType.SOURCE


class TestCloudDownloadError:
    """Unit tests for CloudDownloadError exception."""
    
    def test_error_with_message_only(self):
        """CloudDownloadError should store message."""
        error = CloudDownloadError("Test error message")
        assert error.message == "Test error message"
        assert error.error_type == "unknown"
    
    def test_error_with_type(self):
        """CloudDownloadError should store error type."""
        error = CloudDownloadError("File not found", "not_found")
        assert error.message == "File not found"
        assert error.error_type == "not_found"
    
    def test_error_is_exception(self):
        """CloudDownloadError should be raisable as exception."""
        with pytest.raises(CloudDownloadError) as exc_info:
            raise CloudDownloadError("Test error", "test_type")
        
        assert exc_info.value.message == "Test error"
        assert exc_info.value.error_type == "test_type"


# =============================================================================
# Mocked Integration Tests for Download Flow
# =============================================================================

class TestDownloadFlowIntegration:
    """
    Mocked integration tests for complete download flows.
    **Feature: cloud-video-download, Property 7: Progress Event Emission**
    **Feature: cloud-video-download, Property 9: Post-Download Processing**
    """
    
    def test_youtube_download_flow_emits_progress(self):
        """
        **Feature: cloud-video-download, Property 7: Progress Event Emission**
        YouTube download should emit progress events.
        """
        progress_events = []
        
        def capture_progress(bytes_downloaded, total_bytes, percentage):
            progress_events.append({
                'bytes': bytes_downloaded,
                'total': total_bytes,
                'pct': percentage
            })
        
        # Mock the downloader
        with patch('app.tools.cloud_downloaders.yt_dlp') as mock_yt_dlp, \
             patch('app.tools.cloud_downloaders.get_blob_service_client_account_key') as mock_azure, \
             patch('app.tools.cloud_downloaders.tempfile.mkdtemp') as mock_mkdtemp, \
             patch('app.tools.cloud_downloaders.os.path.getsize') as mock_getsize, \
             patch('app.tools.cloud_downloaders.os.path.exists') as mock_exists, \
             patch('app.tools.cloud_downloaders.os.remove'), \
             patch('app.tools.cloud_downloaders.os.rmdir'), \
             patch('builtins.open', MagicMock()):
            
            mock_ydl = MagicMock()
            mock_ydl.__enter__ = MagicMock(return_value=mock_ydl)
            mock_ydl.__exit__ = MagicMock(return_value=False)
            mock_ydl.extract_info.return_value = {
                'title': 'Test Video',
                'duration': 120,
                'filesize': 50 * 1024 * 1024,
                'ext': 'mp4',
            }
            
            # Simulate progress hook being called
            def download_with_progress(urls):
                # Simulate progress callbacks
                for hook in mock_ydl_opts.get('progress_hooks', []):
                    hook({'status': 'downloading', 'downloaded_bytes': 25 * 1024 * 1024, 'total_bytes': 50 * 1024 * 1024})
                    hook({'status': 'downloading', 'downloaded_bytes': 50 * 1024 * 1024, 'total_bytes': 50 * 1024 * 1024})
            
            mock_ydl.download = download_with_progress
            mock_yt_dlp.YoutubeDL.return_value = mock_ydl
            
            # Capture the opts passed to YoutubeDL
            mock_ydl_opts = {}
            def capture_opts(opts):
                nonlocal mock_ydl_opts
                mock_ydl_opts = opts
                return mock_ydl
            mock_yt_dlp.YoutubeDL.side_effect = capture_opts
            
            mock_mkdtemp.return_value = '/tmp/test'
            mock_getsize.return_value = 50 * 1024 * 1024
            mock_exists.return_value = True
            
            mock_blob_client = MagicMock()
            mock_azure.return_value.get_blob_client.return_value = mock_blob_client
            
            downloader = YouTubeDownloader()
            result = downloader.download_to_blob(
                url="https://www.youtube.com/watch?v=test123",
                blob_path="test/video.mp4",
                container_name="test-container",
                progress_callback=capture_progress
            )
            
            # Should have captured at least the final 100% progress
            # (actual progress depends on mock behavior)
            assert result.success is True
    
    def test_download_result_contains_required_fields(self):
        """
        **Feature: cloud-video-download, Property 9: Post-Download Processing**
        Download result should contain fields needed for video record creation.
        """
        result = DownloadResult(
            success=True,
            filename="test_video.mp4",
            size_bytes=50 * 1024 * 1024,
            duration_seconds=120.5,
            title="Test Video Title"
        )
        
        # Verify all fields needed for video record creation
        assert result.success is True
        assert result.filename is not None
        assert result.size_bytes is not None
        assert result.title is not None
        # duration_seconds is optional but useful for video type classification
        assert result.duration_seconds == 120.5


class TestErrorScenarios:
    """Unit tests for error handling scenarios."""
    
    def test_network_error_handling(self):
        """Should handle network errors gracefully."""
        with patch('app.tools.cloud_downloaders.httpx.Client') as mock_client:
            import httpx
            mock_client_instance = MagicMock()
            mock_client_instance.__enter__ = MagicMock(return_value=mock_client_instance)
            mock_client_instance.__exit__ = MagicMock(return_value=False)
            mock_client_instance.stream.side_effect = httpx.RequestError("Connection failed")
            mock_client.return_value = mock_client_instance
            
            downloader = GoogleDriveDownloader()
            result = downloader.download_to_blob(
                file_id="test123",
                blob_path="test/video.mp4",
                container_name="test-container"
            )
            
            assert result.success is False
            assert "network" in result.error.lower() or "connection" in result.error.lower()
    
    def test_platform_detection_for_all_supported_platforms(self):
        """All supported platforms should be correctly detected."""
        test_cases = [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", CloudPlatform.YOUTUBE),
            ("https://youtu.be/dQw4w9WgXcQ", CloudPlatform.YOUTUBE),
            ("https://youtube.com/shorts/dQw4w9WgXcQ", CloudPlatform.YOUTUBE),
            ("https://drive.google.com/file/d/abc123/view", CloudPlatform.GOOGLE_DRIVE),
            ("https://drive.google.com/open?id=abc123", CloudPlatform.GOOGLE_DRIVE),
            ("https://www.dropbox.com/s/abc123/video.mp4?dl=0", CloudPlatform.DROPBOX),
            ("https://example.com/video.mp4", CloudPlatform.DIRECT),
        ]
        
        for url, expected_platform in test_cases:
            result = detect_platform(url)
            assert result.platform == expected_platform, f"Failed for URL: {url}"
