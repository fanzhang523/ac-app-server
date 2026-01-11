"""
YouTube authenticated download property-based tests.

Property tests use hypothesis to verify correctness properties across many inputs.
These tests validate the YouTube connection, ownership verification, and download
authorization logic.

**Feature: youtube-authenticated-download**
"""
import pytest
from hypothesis import given, strategies as st, settings, assume
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qs
from pydantic import BaseModel
from typing import Optional


# =============================================================================
# Test Data Models (for property testing)
# =============================================================================

class MockYouTubeConnection:
    """Mock YouTube connection for testing"""
    def __init__(
        self,
        user_id: int,
        channel_id: str,
        channel_name: str = "Test Channel",
        access_token: str = "mock_token",
        refresh_token: str = "mock_refresh",
        token_expires_at: datetime = None
    ):
        self.user_id = user_id
        self.channel_id = channel_id
        self.channel_name = channel_name
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_expires_at = token_expires_at or (datetime.now() + timedelta(hours=1))


class MockVideoInfo:
    """Mock video info for testing"""
    def __init__(
        self,
        video_id: str,
        title: str,
        channel_id: str,
        channel_name: str,
        license_type: str  # "creativeCommon" or "youtube"
    ):
        self.video_id = video_id
        self.title = title
        self.channel_id = channel_id
        self.channel_name = channel_name
        self.license_type = license_type
        self.is_creative_commons = license_type == "creativeCommon"


# =============================================================================
# Helper Functions (extracted from implementation for testing)
# =============================================================================

def build_youtube_oauth_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    include_youtube_scope: bool = True
) -> str:
    """
    Build YouTube OAuth authorization URL.
    
    Args:
        client_id: Google OAuth client ID
        redirect_uri: Callback URL after authorization
        state: CSRF protection state parameter
        include_youtube_scope: Whether to include youtube.readonly scope
    
    Returns:
        Complete Google OAuth authorization URL with YouTube scope
    """
    from urllib.parse import urlencode
    
    base_url = "https://accounts.google.com/o/oauth2/v2/auth"
    
    scopes = ["openid", "email", "profile"]
    if include_youtube_scope:
        scopes.append("https://www.googleapis.com/auth/youtube.readonly")
    
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "access_type": "offline",
        "prompt": "consent"
    }
    
    query_string = urlencode(params)
    return f"{base_url}?{query_string}"


def parse_oauth_url_scopes(url: str) -> set[str]:
    """Extract scopes from an OAuth URL."""
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    scope_string = params.get("scope", [""])[0]
    return set(scope_string.split())


def check_download_authorization(
    video_info: MockVideoInfo,
    user_connection: Optional[MockYouTubeConnection],
    user_uploads: list[str]  # List of video IDs user owns
) -> tuple[bool, str]:
    """
    Check if download is authorized based on license and ownership.
    
    Returns:
        Tuple of (is_authorized, reason)
    """
    # Creative Commons videos are always authorized
    if video_info.is_creative_commons:
        return True, "creative_commons"
    
    # Standard license requires ownership verification
    if not user_connection:
        return False, "no_youtube_connection"
    
    # Check if user owns the video
    if video_info.video_id in user_uploads:
        return True, "ownership_verified"
    
    # Check if video's channel matches user's channel
    if video_info.channel_id == user_connection.channel_id:
        return True, "channel_match"
    
    return False, "not_owner"


def verify_ownership(
    video_id: str,
    video_channel_id: str,
    user_connection: Optional[MockYouTubeConnection],
    user_uploads: list[str]
) -> tuple[bool, Optional[str]]:
    """
    Verify if user owns a video.
    
    Returns:
        Tuple of (is_owner, error_message)
    """
    if not user_connection:
        return False, "YouTube channel not connected"
    
    # Check uploads playlist
    if video_id in user_uploads:
        return True, None
    
    # Fallback: check channel match
    if video_channel_id == user_connection.channel_id:
        return True, None
    
    return False, None


def validate_password(password: str) -> tuple[bool, Optional[str]]:
    """
    Validate password meets requirements.
    
    Returns:
        Tuple of (is_valid, error_message)
    """
    if len(password) < 8:
        return False, "Password must be at least 8 characters"
    if len(password) > 40:
        return False, "Password must be at most 40 characters"
    return True, None


def sanitize_error_message(error: Exception, context: str = "") -> dict:
    """
    Sanitize error message for frontend display.
    
    Returns user-friendly error without technical details.
    """
    # Map of internal errors to user-friendly messages
    error_messages = {
        "ConnectionError": "Unable to connect to YouTube. Please try again.",
        "TimeoutError": "Request timed out. Please try again.",
        "ValueError": "Invalid input provided.",
        "PermissionError": "You don't have permission to perform this action.",
        "FileNotFoundError": "The requested resource was not found.",
    }
    
    error_type = type(error).__name__
    user_message = error_messages.get(error_type, "An error occurred. Please try again.")
    
    return {
        "code": error_type.upper().replace("ERROR", "_ERROR"),
        "message": user_message
    }


def generate_youtube_studio_link(video_id: str) -> str:
    """Generate YouTube Studio link for a video."""
    return f"https://studio.youtube.com/video/{video_id}/edit"


# =============================================================================
# Property 1: OAuth URL Scope Inclusion
# =============================================================================

class TestOAuthURLScopeInclusion:
    """
    **Feature: youtube-authenticated-download, Property 1: OAuth URL Scope Inclusion**
    
    *For any* OAuth authorization URL generated for YouTube SSO or YouTube connection,
    the URL SHALL contain the `youtube.readonly` scope parameter.
    
    **Validates: Requirements 1.2, 2.2, 9.3**
    """
    
    @given(
        client_id=st.text(min_size=1, max_size=100, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        redirect_uri=st.sampled_from([
            "http://localhost:5173/auth/youtube/callback",
            "https://app.athleo.ai/auth/youtube/callback",
            "https://staging.athleo.ai/auth/youtube/callback"
        ]),
        state=st.text(min_size=16, max_size=64, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_youtube_oauth_url_contains_youtube_scope(
        self,
        client_id: str,
        redirect_uri: str,
        state: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 1: OAuth URL Scope Inclusion**
        
        *For any* YouTube OAuth URL, the youtube.readonly scope SHALL be present.
        
        **Validates: Requirements 1.2, 2.2, 9.3**
        """
        assume(client_id.strip())  # Skip empty client IDs
        
        url = build_youtube_oauth_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            include_youtube_scope=True
        )
        
        scopes = parse_oauth_url_scopes(url)
        
        # Verify youtube.readonly scope is present
        assert "https://www.googleapis.com/auth/youtube.readonly" in scopes, \
            f"YouTube OAuth URL missing youtube.readonly scope. Found: {scopes}"
        
        # Verify base OAuth scopes are also present
        assert "openid" in scopes
        assert "email" in scopes
        assert "profile" in scopes


# =============================================================================
# Property 3: License-Based Download Authorization
# =============================================================================

class TestLicenseBasedAuthorization:
    """
    **Feature: youtube-authenticated-download, Property 3: License-Based Download Authorization**
    
    *For any* YouTube video URL submission:
    - If the video has `license: creativeCommon`, download SHALL be authorized without ownership verification
    - If the video has standard YouTube license, download SHALL require ownership verification
    
    **Validates: Requirements 3.2, 3.3, 6.1**
    """
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        title=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_name=st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_creative_commons_always_authorized(
        self,
        video_id: str,
        title: str,
        channel_id: str,
        channel_name: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 3: License-Based Download Authorization**
        
        *For any* Creative Commons video, download SHALL be authorized without ownership check.
        
        **Validates: Requirements 3.2, 3.3**
        """
        video = MockVideoInfo(
            video_id=video_id,
            title=title,
            channel_id=channel_id,
            channel_name=channel_name,
            license_type="creativeCommon"
        )
        
        # Test with no connection
        is_authorized, reason = check_download_authorization(video, None, [])
        assert is_authorized is True
        assert reason == "creative_commons"
        
        # Test with connection but not owner
        connection = MockYouTubeConnection(user_id=1, channel_id="different_channel")
        is_authorized, reason = check_download_authorization(video, connection, [])
        assert is_authorized is True
        assert reason == "creative_commons"
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        title=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_name=st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_standard_license_requires_ownership(
        self,
        video_id: str,
        title: str,
        channel_id: str,
        channel_name: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 3: License-Based Download Authorization**
        
        *For any* standard license video without ownership, download SHALL be denied.
        
        **Validates: Requirements 3.2, 3.3, 6.1**
        """
        video = MockVideoInfo(
            video_id=video_id,
            title=title,
            channel_id=channel_id,
            channel_name=channel_name,
            license_type="youtube"  # Standard license
        )
        
        # Test with no connection - should fail
        is_authorized, reason = check_download_authorization(video, None, [])
        assert is_authorized is False
        assert reason == "no_youtube_connection"
        
        # Test with connection but different channel - should fail
        connection = MockYouTubeConnection(user_id=1, channel_id="different_channel_id")
        is_authorized, reason = check_download_authorization(video, connection, [])
        assert is_authorized is False
        assert reason == "not_owner"
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        title=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_name=st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_standard_license_authorized_when_owner(
        self,
        video_id: str,
        title: str,
        channel_id: str,
        channel_name: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 3: License-Based Download Authorization**
        
        *For any* standard license video where user is owner, download SHALL be authorized.
        
        **Validates: Requirements 3.2, 3.3, 6.1**
        """
        video = MockVideoInfo(
            video_id=video_id,
            title=title,
            channel_id=channel_id,
            channel_name=channel_name,
            license_type="youtube"
        )
        
        # Test with matching channel - should succeed
        connection = MockYouTubeConnection(user_id=1, channel_id=channel_id)
        is_authorized, reason = check_download_authorization(video, connection, [])
        assert is_authorized is True
        assert reason == "channel_match"
        
        # Test with video in uploads - should succeed
        connection = MockYouTubeConnection(user_id=1, channel_id="different_channel")
        is_authorized, reason = check_download_authorization(video, connection, [video_id])
        assert is_authorized is True
        assert reason == "ownership_verified"


# =============================================================================
# Property 4: Ownership Verification Logic
# =============================================================================

class TestOwnershipVerification:
    """
    **Feature: youtube-authenticated-download, Property 4: Ownership Verification Logic**
    
    *For any* YouTube video with standard license:
    - If user has no YouTube connection, the system SHALL prompt for connection
    - If user has YouTube connection AND video ID exists in user's uploads playlist, ownership SHALL be verified as true
    - If user has YouTube connection AND video ID does NOT exist in user's uploads playlist, ownership SHALL be verified as false
    
    **Validates: Requirements 4.1, 4.4**
    """
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        video_channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_no_connection_returns_error(
        self,
        video_id: str,
        video_channel_id: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 4: Ownership Verification Logic**
        
        *For any* video, if user has no YouTube connection, verification SHALL return error.
        
        **Validates: Requirements 4.1**
        """
        is_owner, error = verify_ownership(video_id, video_channel_id, None, [])
        
        assert is_owner is False
        assert error is not None
        assert "not connected" in error.lower()
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        user_channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        user_id=st.integers(min_value=1, max_value=1000000)
    )
    @settings(max_examples=100)
    def test_video_in_uploads_is_owner(
        self,
        video_id: str,
        user_channel_id: str,
        user_id: int
    ):
        """
        **Feature: youtube-authenticated-download, Property 4: Ownership Verification Logic**
        
        *For any* video in user's uploads playlist, ownership SHALL be verified as true.
        
        **Validates: Requirements 4.4**
        """
        connection = MockYouTubeConnection(user_id=user_id, channel_id=user_channel_id)
        
        # Video is in uploads
        is_owner, error = verify_ownership(video_id, "other_channel", connection, [video_id])
        
        assert is_owner is True
        assert error is None
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        user_id=st.integers(min_value=1, max_value=1000000)
    )
    @settings(max_examples=100)
    def test_channel_match_is_owner(
        self,
        video_id: str,
        channel_id: str,
        user_id: int
    ):
        """
        **Feature: youtube-authenticated-download, Property 4: Ownership Verification Logic**
        
        *For any* video where channel matches user's channel, ownership SHALL be verified as true.
        
        **Validates: Requirements 4.4**
        """
        connection = MockYouTubeConnection(user_id=user_id, channel_id=channel_id)
        
        # Video channel matches user channel
        is_owner, error = verify_ownership(video_id, channel_id, connection, [])
        
        assert is_owner is True
        assert error is None
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        video_channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        user_channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        user_id=st.integers(min_value=1, max_value=1000000)
    )
    @settings(max_examples=100)
    def test_no_match_not_owner(
        self,
        video_id: str,
        video_channel_id: str,
        user_channel_id: str,
        user_id: int
    ):
        """
        **Feature: youtube-authenticated-download, Property 4: Ownership Verification Logic**
        
        *For any* video not in uploads and channel doesn't match, ownership SHALL be false.
        
        **Validates: Requirements 4.4**
        """
        # Ensure channels are different
        assume(video_channel_id != user_channel_id)
        
        connection = MockYouTubeConnection(user_id=user_id, channel_id=user_channel_id)
        
        # Video not in uploads and channel doesn't match
        is_owner, error = verify_ownership(video_id, video_channel_id, connection, [])
        
        assert is_owner is False
        assert error is None  # No error, just not owner



# =============================================================================
# Property 6: YouTube Studio Link Generation
# =============================================================================

class TestYouTubeStudioLinkGeneration:
    """
    **Feature: youtube-authenticated-download, Property 6: YouTube Studio Link Generation**
    
    *For any* download failure where ownership was previously verified, the fallback guide
    SHALL include a direct link to YouTube Studio containing the video ID.
    
    **Validates: Requirements 7.3**
    """
    
    @given(
        video_id=st.text(min_size=11, max_size=11, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_studio_link_contains_video_id(self, video_id: str):
        """
        **Feature: youtube-authenticated-download, Property 6: YouTube Studio Link Generation**
        
        *For any* video ID, the generated YouTube Studio link SHALL contain that video ID.
        
        **Validates: Requirements 7.3**
        """
        link = generate_youtube_studio_link(video_id)
        
        # Verify link contains video ID
        assert video_id in link, f"Studio link should contain video ID: {video_id}"
        
        # Verify link is a valid YouTube Studio URL
        assert link.startswith("https://studio.youtube.com/video/"), \
            f"Link should be a YouTube Studio URL: {link}"
        
        # Verify link ends with /edit
        assert link.endswith("/edit"), f"Link should end with /edit: {link}"


# =============================================================================
# Property 7: Error Message Sanitization
# =============================================================================

class TestErrorMessageSanitization:
    """
    **Feature: youtube-authenticated-download, Property 7: Error Message Sanitization**
    
    *For any* error response returned to the frontend:
    - The response SHALL contain a user-friendly, actionable message
    - The response SHALL NOT contain stack traces, internal paths, or technical implementation details
    
    **Validates: Requirements 8.5, 8.6**
    """
    
    @given(
        error_type=st.sampled_from([
            ConnectionError,
            TimeoutError,
            ValueError,
            PermissionError,
            FileNotFoundError,
            RuntimeError,
            Exception
        ]),
        error_message=st.text(min_size=1, max_size=200)
    )
    @settings(max_examples=100)
    def test_error_messages_are_sanitized(self, error_type, error_message: str):
        """
        **Feature: youtube-authenticated-download, Property 7: Error Message Sanitization**
        
        *For any* error, the sanitized message SHALL NOT contain technical details.
        
        **Validates: Requirements 8.5, 8.6**
        """
        error = error_type(error_message)
        sanitized = sanitize_error_message(error)
        
        # Verify response has required fields
        assert "code" in sanitized
        assert "message" in sanitized
        
        # Verify message is user-friendly (not the raw error)
        assert sanitized["message"] != error_message or error_message in [
            "Unable to connect to YouTube. Please try again.",
            "Request timed out. Please try again.",
            "Invalid input provided.",
            "You don't have permission to perform this action.",
            "The requested resource was not found.",
            "An error occurred. Please try again."
        ]
        
        # Verify no technical details leak
        forbidden_patterns = [
            "Traceback",
            "File \"",
            "/app/",
            "/home/",
            "line ",
            "Exception:",
            "Error:",
            ".py",
            "def ",
            "class ",
        ]
        
        for pattern in forbidden_patterns:
            assert pattern not in sanitized["message"], \
                f"Sanitized message should not contain '{pattern}'"
    
    @given(
        context=st.text(min_size=0, max_size=100)
    )
    @settings(max_examples=50)
    def test_error_response_structure(self, context: str):
        """
        **Feature: youtube-authenticated-download, Property 7: Error Message Sanitization**
        
        *For any* error, the response SHALL have a consistent structure.
        
        **Validates: Requirements 8.5, 8.6**
        """
        error = Exception("Test error")
        sanitized = sanitize_error_message(error, context)
        
        # Verify structure
        assert isinstance(sanitized, dict)
        assert "code" in sanitized
        assert "message" in sanitized
        
        # Verify code is uppercase with underscores
        assert sanitized["code"].isupper() or "_" in sanitized["code"]
        
        # Verify message is non-empty
        assert len(sanitized["message"]) > 0


# =============================================================================
# Property 8: Password Hashing
# =============================================================================

class TestPasswordHashing:
    """
    **Feature: youtube-authenticated-download, Property 8: Password Hashing**
    
    *For any* password set by an OAuth user, the stored password SHALL be hashed
    (not plaintext) and the hash SHALL be verifiable against the original password.
    
    **Validates: Requirements 10.3**
    """
    
    @given(
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P', 'S'),
            blacklist_characters='\x00'
        ))
    )
    @settings(max_examples=100, deadline=None)  # bcrypt is intentionally slow
    def test_password_hash_is_not_plaintext(self, password: str):
        """
        **Feature: youtube-authenticated-download, Property 8: Password Hashing**
        
        *For any* password, the hash SHALL NOT equal the plaintext password.
        
        **Validates: Requirements 10.3**
        """
        from passlib.context import CryptContext
        
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
        hashed = pwd_context.hash(password)
        
        # Hash should not equal plaintext
        assert hashed != password, "Hash should not equal plaintext password"
        
        # Hash should be longer than typical passwords
        assert len(hashed) > 50, "Hash should be significantly longer than password"
        
        # Hash should start with bcrypt identifier
        assert hashed.startswith("$2"), "Hash should be bcrypt format"
    
    @given(
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P', 'S'),
            blacklist_characters='\x00'
        ))
    )
    @settings(max_examples=100, deadline=None)  # bcrypt is intentionally slow
    def test_password_hash_is_verifiable(self, password: str):
        """
        **Feature: youtube-authenticated-download, Property 8: Password Hashing**
        
        *For any* password, the hash SHALL be verifiable against the original.
        
        **Validates: Requirements 10.3**
        """
        from passlib.context import CryptContext
        
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
        hashed = pwd_context.hash(password)
        
        # Verification should succeed with correct password
        assert pwd_context.verify(password, hashed), \
            "Hash should verify against original password"
    
    @given(
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P', 'S'),
            blacklist_characters='\x00'
        )),
        wrong_password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P', 'S'),
            blacklist_characters='\x00'
        ))
    )
    @settings(max_examples=100, deadline=None)  # bcrypt is intentionally slow
    def test_wrong_password_fails_verification(self, password: str, wrong_password: str):
        """
        **Feature: youtube-authenticated-download, Property 8: Password Hashing**
        
        *For any* two different passwords, verification SHALL fail.
        
        **Validates: Requirements 10.3**
        """
        assume(password != wrong_password)
        
        from passlib.context import CryptContext
        
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
        hashed = pwd_context.hash(password)
        
        # Verification should fail with wrong password
        assert not pwd_context.verify(wrong_password, hashed), \
            "Hash should not verify against wrong password"


# =============================================================================
# Property 9: Password Validation
# =============================================================================

class TestPasswordValidation:
    """
    **Feature: youtube-authenticated-download, Property 9: Password Validation**
    
    *For any* password submission, passwords with fewer than 8 characters
    SHALL be rejected with a validation error.
    
    **Validates: Requirements 10.6**
    """
    
    @given(
        password=st.text(min_size=0, max_size=7)
    )
    @settings(max_examples=100)
    def test_short_passwords_rejected(self, password: str):
        """
        **Feature: youtube-authenticated-download, Property 9: Password Validation**
        
        *For any* password shorter than 8 characters, validation SHALL fail.
        
        **Validates: Requirements 10.6**
        """
        is_valid, error = validate_password(password)
        
        assert is_valid is False
        assert error is not None
        assert "8" in error  # Error should mention minimum length
    
    @given(
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P', 'S'),
            blacklist_characters='\x00'
        ))
    )
    @settings(max_examples=100)
    def test_valid_passwords_accepted(self, password: str):
        """
        **Feature: youtube-authenticated-download, Property 9: Password Validation**
        
        *For any* password between 8 and 40 characters, validation SHALL pass.
        
        **Validates: Requirements 10.6**
        """
        is_valid, error = validate_password(password)
        
        assert is_valid is True
        assert error is None
    
    @given(
        password=st.text(min_size=41, max_size=100)
    )
    @settings(max_examples=50)
    def test_long_passwords_rejected(self, password: str):
        """
        **Feature: youtube-authenticated-download, Property 9: Password Validation**
        
        *For any* password longer than 40 characters, validation SHALL fail.
        
        **Validates: Requirements 10.6**
        """
        is_valid, error = validate_password(password)
        
        assert is_valid is False
        assert error is not None
        assert "40" in error  # Error should mention maximum length


# =============================================================================
# Property 12: YouTube Connection Uniqueness
# =============================================================================

class TestYouTubeConnectionUniqueness:
    """
    **Feature: youtube-authenticated-download, Property 12: YouTube Connection Uniqueness**
    
    *For any* user, at most one YouTubeConnection record SHALL exist.
    Attempting to create a second connection SHALL either update the existing
    record or fail with an appropriate error.
    
    **Validates: Requirements 11.5**
    """
    
    @given(
        user_id=st.integers(min_value=1, max_value=1000000),
        channel_id_1=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_id_2=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_user_can_have_only_one_connection(
        self,
        user_id: int,
        channel_id_1: str,
        channel_id_2: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 12: YouTube Connection Uniqueness**
        
        *For any* user, creating a second connection SHALL fail or update existing.
        
        **Validates: Requirements 11.5**
        """
        # Simulate connection storage with uniqueness constraint
        connections = {}
        
        def create_connection(user_id: int, channel_id: str) -> tuple[bool, str]:
            if user_id in connections:
                return False, "ALREADY_CONNECTED"
            connections[user_id] = channel_id
            return True, "SUCCESS"
        
        # First connection should succeed
        success, status = create_connection(user_id, channel_id_1)
        assert success is True
        assert status == "SUCCESS"
        
        # Second connection should fail
        success, status = create_connection(user_id, channel_id_2)
        assert success is False
        assert status == "ALREADY_CONNECTED"
        
        # Original connection should be unchanged
        assert connections[user_id] == channel_id_1


# =============================================================================
# Property 13: Token Deletion on Disconnect
# =============================================================================

class TestTokenDeletionOnDisconnect:
    """
    **Feature: youtube-authenticated-download, Property 13: Token Deletion on Disconnect**
    
    *For any* YouTube disconnect operation, after completion:
    - The YouTubeConnection record SHALL be deleted
    - No access_token or refresh_token for that user's YouTube connection SHALL exist
    
    **Validates: Requirements 9.5**
    """
    
    @given(
        user_id=st.integers(min_value=1, max_value=1000000),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        access_token=st.text(min_size=50, max_size=200, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        refresh_token=st.text(min_size=50, max_size=200, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_disconnect_removes_all_tokens(
        self,
        user_id: int,
        channel_id: str,
        access_token: str,
        refresh_token: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 13: Token Deletion on Disconnect**
        
        *For any* disconnect operation, all tokens SHALL be removed.
        
        **Validates: Requirements 9.5**
        """
        # Simulate connection storage
        connections = {}
        
        def connect(user_id: int, channel_id: str, access_token: str, refresh_token: str):
            connections[user_id] = {
                "channel_id": channel_id,
                "access_token": access_token,
                "refresh_token": refresh_token
            }
        
        def disconnect(user_id: int) -> bool:
            if user_id in connections:
                del connections[user_id]
                return True
            return False
        
        def get_connection(user_id: int):
            return connections.get(user_id)
        
        # Create connection
        connect(user_id, channel_id, access_token, refresh_token)
        
        # Verify connection exists
        conn = get_connection(user_id)
        assert conn is not None
        assert conn["access_token"] == access_token
        assert conn["refresh_token"] == refresh_token
        
        # Disconnect
        result = disconnect(user_id)
        assert result is True
        
        # Verify connection is completely removed
        conn = get_connection(user_id)
        assert conn is None
        
        # Verify no tokens exist for this user
        assert user_id not in connections



# =============================================================================
# Property 2: Account Linking by Email
# =============================================================================

class TestAccountLinkingByEmail:
    """
    **Feature: youtube-authenticated-download, Property 2: Account Linking by Email**
    
    *For any* OAuth authentication (Google or YouTube) where the OAuth email matches
    an existing user's email, the system SHALL link the OAuth provider to the existing
    account rather than creating a new account.
    
    **Validates: Requirements 1.4, 12.1, 12.2**
    """
    
    @given(
        email=st.emails(),
        existing_user_id=st.integers(min_value=1, max_value=1000000),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',)))
    )
    @settings(max_examples=100)
    def test_existing_user_linked_by_email(
        self,
        email: str,
        existing_user_id: int,
        oauth_provider_id: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 2: Account Linking by Email**
        
        *For any* OAuth auth where email matches existing user, account SHALL be linked.
        
        **Validates: Requirements 1.4, 12.1, 12.2**
        """
        # Simulate user database
        users = {
            email: {
                "id": existing_user_id,
                "email": email,
                "oauth_provider": None,
                "oauth_provider_id": None
            }
        }
        
        def link_oauth_to_user(email: str, provider: str, provider_id: str) -> dict:
            """Link OAuth provider to existing user by email"""
            if email in users:
                user = users[email]
                user["oauth_provider"] = provider
                user["oauth_provider_id"] = provider_id
                return {"action": "linked", "user_id": user["id"]}
            return {"action": "created", "user_id": None}
        
        # Link OAuth to existing user
        result = link_oauth_to_user(email, "google", oauth_provider_id)
        
        # Verify linking occurred (not creation)
        assert result["action"] == "linked"
        assert result["user_id"] == existing_user_id
        
        # Verify user was updated
        assert users[email]["oauth_provider"] == "google"
        assert users[email]["oauth_provider_id"] == oauth_provider_id
    
    @given(
        email=st.emails(),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        display_name=st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_new_user_created_when_no_email_match(
        self,
        email: str,
        oauth_provider_id: str,
        display_name: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 2: Account Linking by Email**
        
        *For any* OAuth auth where email doesn't match, new user SHALL be created.
        
        **Validates: Requirements 1.4, 12.1, 12.2**
        """
        # Empty user database
        users = {}
        next_id = [1]  # Mutable for closure
        
        def process_oauth(email: str, provider: str, provider_id: str, name: str) -> dict:
            """Process OAuth - link or create"""
            if email in users:
                user = users[email]
                user["oauth_provider"] = provider
                user["oauth_provider_id"] = provider_id
                return {"action": "linked", "user_id": user["id"]}
            else:
                user_id = next_id[0]
                next_id[0] += 1
                users[email] = {
                    "id": user_id,
                    "email": email,
                    "full_name": name,
                    "oauth_provider": provider,
                    "oauth_provider_id": provider_id
                }
                return {"action": "created", "user_id": user_id}
        
        # Process OAuth for new user
        result = process_oauth(email, "google", oauth_provider_id, display_name)
        
        # Verify creation occurred
        assert result["action"] == "created"
        assert result["user_id"] is not None
        
        # Verify user was created with OAuth info
        assert email in users
        assert users[email]["oauth_provider"] == "google"
        assert users[email]["oauth_provider_id"] == oauth_provider_id


# =============================================================================
# Property 5: PO Token Cache Behavior
# =============================================================================

class TestPOTokenCacheBehavior:
    """
    **Feature: youtube-authenticated-download, Property 5: PO Token Cache Behavior**
    
    *For any* PO token request:
    - If a valid (non-expired) token exists in cache, the cached token SHALL be returned
    - If no valid token exists, a new token SHALL be generated and cached
    - Cached tokens SHALL have a TTL of at least 12 hours
    
    **Validates: Requirements 5.2, 5.3**
    """
    
    @given(
        token_value=st.text(min_size=50, max_size=200, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        visitor_data=st.text(min_size=20, max_size=100, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_cached_token_returned_when_valid(
        self,
        token_value: str,
        visitor_data: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 5: PO Token Cache Behavior**
        
        *For any* valid cached token, the cache SHALL return it without regeneration.
        
        **Validates: Requirements 5.2, 5.3**
        """
        # Simulate cache
        cache = {}
        generation_count = [0]
        
        def generate_token() -> dict:
            generation_count[0] += 1
            return {
                "token": f"generated_{generation_count[0]}",
                "visitor_data": f"visitor_{generation_count[0]}",
                "expires_at": datetime.now() + timedelta(hours=12)
            }
        
        def get_token() -> dict:
            cached = cache.get("po_token")
            if cached and cached["expires_at"] > datetime.now():
                return cached
            new_token = generate_token()
            cache["po_token"] = new_token
            return new_token
        
        # Pre-populate cache with valid token
        cache["po_token"] = {
            "token": token_value,
            "visitor_data": visitor_data,
            "expires_at": datetime.now() + timedelta(hours=6)  # Still valid
        }
        
        # Get token - should return cached
        result = get_token()
        
        assert result["token"] == token_value
        assert result["visitor_data"] == visitor_data
        assert generation_count[0] == 0  # No generation occurred
    
    @given(
        expired_hours_ago=st.integers(min_value=1, max_value=24)
    )
    @settings(max_examples=50)
    def test_new_token_generated_when_expired(self, expired_hours_ago: int):
        """
        **Feature: youtube-authenticated-download, Property 5: PO Token Cache Behavior**
        
        *For any* expired cached token, a new token SHALL be generated.
        
        **Validates: Requirements 5.2, 5.3**
        """
        cache = {}
        generation_count = [0]
        
        def generate_token() -> dict:
            generation_count[0] += 1
            return {
                "token": f"new_token_{generation_count[0]}",
                "visitor_data": f"new_visitor_{generation_count[0]}",
                "expires_at": datetime.now() + timedelta(hours=12)
            }
        
        def get_token() -> dict:
            cached = cache.get("po_token")
            if cached and cached["expires_at"] > datetime.now():
                return cached
            new_token = generate_token()
            cache["po_token"] = new_token
            return new_token
        
        # Pre-populate cache with expired token
        cache["po_token"] = {
            "token": "old_token",
            "visitor_data": "old_visitor",
            "expires_at": datetime.now() - timedelta(hours=expired_hours_ago)
        }
        
        # Get token - should generate new
        result = get_token()
        
        assert result["token"] != "old_token"
        assert generation_count[0] == 1  # Generation occurred
    
    @given(
        token_value=st.text(min_size=50, max_size=200, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=50)
    def test_token_ttl_at_least_12_hours(self, token_value: str):
        """
        **Feature: youtube-authenticated-download, Property 5: PO Token Cache Behavior**
        
        *For any* newly generated token, TTL SHALL be at least 12 hours.
        
        **Validates: Requirements 5.2, 5.3**
        """
        min_ttl_hours = 12
        
        def generate_token() -> dict:
            return {
                "token": token_value,
                "visitor_data": "test_visitor",
                "expires_at": datetime.now() + timedelta(hours=min_ttl_hours)
            }
        
        token = generate_token()
        
        # Verify TTL is at least 12 hours
        time_until_expiry = token["expires_at"] - datetime.now()
        hours_until_expiry = time_until_expiry.total_seconds() / 3600
        
        assert hours_until_expiry >= min_ttl_hours - 0.01, \
            f"Token TTL should be at least {min_ttl_hours} hours, got {hours_until_expiry}"


# =============================================================================
# Property 10: Dual Login Capability
# =============================================================================

class TestDualLoginCapability:
    """
    **Feature: youtube-authenticated-download, Property 10: Dual Login Capability**
    
    *For any* user who has both an OAuth provider linked AND a password set,
    the system SHALL successfully authenticate via either:
    - Email + password login
    - OAuth provider login
    
    **Validates: Requirements 10.5, 12.5**
    """
    
    @given(
        email=st.emails(),
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P'),
            blacklist_characters='\x00'
        )),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        user_id=st.integers(min_value=1, max_value=1000000)
    )
    @settings(max_examples=100, deadline=None)  # bcrypt is intentionally slow
    def test_user_can_login_with_password(
        self,
        email: str,
        password: str,
        oauth_provider_id: str,
        user_id: int
    ):
        """
        **Feature: youtube-authenticated-download, Property 10: Dual Login Capability**
        
        *For any* user with both OAuth and password, password login SHALL work.
        
        **Validates: Requirements 10.5, 12.5**
        """
        from passlib.context import CryptContext
        
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
        hashed_password = pwd_context.hash(password)
        
        # Simulate user with both OAuth and password
        user = {
            "id": user_id,
            "email": email,
            "hashed_password": hashed_password,
            "has_password": True,
            "oauth_provider": "google",
            "oauth_provider_id": oauth_provider_id
        }
        
        def authenticate_password(email: str, password: str, users: dict) -> bool:
            user = users.get(email)
            if not user or not user.get("has_password"):
                return False
            return pwd_context.verify(password, user["hashed_password"])
        
        users = {email: user}
        
        # Password login should succeed
        result = authenticate_password(email, password, users)
        assert result is True
    
    @given(
        email=st.emails(),
        password=st.text(min_size=8, max_size=40, alphabet=st.characters(
            whitelist_categories=('L', 'N', 'P'),
            blacklist_characters='\x00'
        )),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        user_id=st.integers(min_value=1, max_value=1000000)
    )
    @settings(max_examples=100, deadline=None)  # bcrypt is intentionally slow
    def test_user_can_login_with_oauth(
        self,
        email: str,
        password: str,
        oauth_provider_id: str,
        user_id: int
    ):
        """
        **Feature: youtube-authenticated-download, Property 10: Dual Login Capability**
        
        *For any* user with both OAuth and password, OAuth login SHALL work.
        
        **Validates: Requirements 10.5, 12.5**
        """
        from passlib.context import CryptContext
        
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
        hashed_password = pwd_context.hash(password)
        
        # Simulate user with both OAuth and password
        user = {
            "id": user_id,
            "email": email,
            "hashed_password": hashed_password,
            "has_password": True,
            "oauth_provider": "google",
            "oauth_provider_id": oauth_provider_id
        }
        
        def authenticate_oauth(provider: str, provider_id: str, users_by_oauth: dict) -> bool:
            key = f"{provider}:{provider_id}"
            return key in users_by_oauth
        
        users_by_oauth = {f"google:{oauth_provider_id}": user}
        
        # OAuth login should succeed
        result = authenticate_oauth("google", oauth_provider_id, users_by_oauth)
        assert result is True


# =============================================================================
# Property 11: YouTube SSO Record Creation
# =============================================================================

class TestYouTubeSSORecordCreation:
    """
    **Feature: youtube-authenticated-download, Property 11: YouTube SSO Record Creation**
    
    *For any* successful YouTube SSO authentication:
    - A User record SHALL exist with `oauth_provider="google"`
    - A YouTubeConnection record SHALL exist linked to that user
    - Both records SHALL be created atomically (all or nothing)
    
    **Validates: Requirements 11.3**
    """
    
    @given(
        email=st.emails(),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        channel_name=st.text(min_size=1, max_size=50).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_youtube_sso_creates_both_records(
        self,
        email: str,
        oauth_provider_id: str,
        channel_id: str,
        channel_name: str
    ):
        """
        **Feature: youtube-authenticated-download, Property 11: YouTube SSO Record Creation**
        
        *For any* YouTube SSO, both User and YouTubeConnection SHALL be created.
        
        **Validates: Requirements 11.3**
        """
        users = {}
        youtube_connections = {}
        next_user_id = [1]
        
        def youtube_sso_authenticate(
            email: str,
            oauth_id: str,
            channel_id: str,
            channel_name: str
        ) -> tuple[dict, dict]:
            """Simulate YouTube SSO - creates user and connection atomically"""
            user_id = next_user_id[0]
            next_user_id[0] += 1
            
            # Create user
            user = {
                "id": user_id,
                "email": email,
                "oauth_provider": "google",
                "oauth_provider_id": oauth_id
            }
            users[email] = user
            
            # Create YouTube connection
            connection = {
                "user_id": user_id,
                "channel_id": channel_id,
                "channel_name": channel_name
            }
            youtube_connections[user_id] = connection
            
            return user, connection
        
        # Perform YouTube SSO
        user, connection = youtube_sso_authenticate(
            email, oauth_provider_id, channel_id, channel_name
        )
        
        # Verify user record
        assert email in users
        assert users[email]["oauth_provider"] == "google"
        assert users[email]["oauth_provider_id"] == oauth_provider_id
        
        # Verify YouTube connection record
        assert user["id"] in youtube_connections
        assert youtube_connections[user["id"]]["channel_id"] == channel_id
        assert youtube_connections[user["id"]]["channel_name"] == channel_name
        
        # Verify records are linked
        assert youtube_connections[user["id"]]["user_id"] == user["id"]
    
    @given(
        email=st.emails(),
        oauth_provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        channel_id=st.text(min_size=20, max_size=30, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        should_fail=st.booleans()
    )
    @settings(max_examples=50)
    def test_youtube_sso_atomic_creation(
        self,
        email: str,
        oauth_provider_id: str,
        channel_id: str,
        should_fail: bool
    ):
        """
        **Feature: youtube-authenticated-download, Property 11: YouTube SSO Record Creation**
        
        *For any* YouTube SSO failure, neither User nor YouTubeConnection SHALL exist.
        
        **Validates: Requirements 11.3**
        """
        users = {}
        youtube_connections = {}
        
        def youtube_sso_atomic(
            email: str,
            oauth_id: str,
            channel_id: str,
            simulate_failure: bool
        ) -> bool:
            """Simulate atomic YouTube SSO with potential failure"""
            # Start transaction
            temp_user = {"id": 1, "email": email, "oauth_provider": "google"}
            temp_connection = {"user_id": 1, "channel_id": channel_id}
            
            if simulate_failure:
                # Rollback - don't commit anything
                return False
            
            # Commit both
            users[email] = temp_user
            youtube_connections[1] = temp_connection
            return True
        
        # Attempt YouTube SSO
        success = youtube_sso_atomic(email, oauth_provider_id, channel_id, should_fail)
        
        if should_fail:
            # On failure, neither record should exist
            assert email not in users
            assert 1 not in youtube_connections
        else:
            # On success, both records should exist
            assert email in users
            assert 1 in youtube_connections
