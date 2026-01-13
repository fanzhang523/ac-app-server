"""YouTube connection and data API endpoints"""
from datetime import datetime, timedelta
from typing import Optional
import httpx
import logging
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlmodel import select

from app.api.deps import SessionDep, CurrentUser
from app.core.config import settings
from app.models import (
    YouTubeConnection,
    YouTubeConnectionPublic,
    YouTubeConnectRequest,
    Message,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# YouTube/Google OAuth constants
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
YOUTUBE_CHANNEL_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_PLAYLIST_ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems"

# YouTube OAuth scopes
YOUTUBE_SCOPES = "openid email profile https://www.googleapis.com/auth/youtube.readonly"


# =============================================================================
# Response Models
# =============================================================================

class YouTubeVideoInfo(BaseModel):
    """Video metadata from YouTube Data API"""
    video_id: str
    title: str
    channel_name: str
    license: str  # "creativeCommon" or "youtube"
    is_downloadable: bool
    requires_ownership: bool


class YouTubeVideoMetadata(BaseModel):
    """Extended video metadata including file size and duration (via yt-dlp)"""
    video_id: str
    title: str
    duration: Optional[float] = None  # seconds
    filesize: Optional[int] = None  # bytes (estimated)
    width: Optional[int] = None
    height: Optional[int] = None
    format_ext: str = "mp4"


class OwnershipVerificationResult(BaseModel):
    """Result of ownership verification"""
    video_id: str
    is_owner: bool
    channel_name: Optional[str] = None
    error: Optional[str] = None


# =============================================================================
# Helper Functions
# =============================================================================

async def exchange_youtube_code_for_tokens(code: str, redirect_uri: str) -> dict:
    """Exchange YouTube OAuth code for access and refresh tokens"""
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Google/YouTube OAuth is not configured"
        )
    
    data = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.post(GOOGLE_TOKEN_URL, data=data)
    
    if response.status_code != 200:
        logger.error(f"YouTube token exchange failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to exchange authorization code"
        )
    
    token_data = response.json()
    
    if "access_token" not in token_data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token response from Google"
        )
    
    return token_data


async def get_youtube_channel_info(access_token: str) -> dict:
    """Get user's YouTube channel info"""
    headers = {"Authorization": f"Bearer {access_token}"}
    params = {
        "part": "snippet",
        "mine": "true"
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.get(YOUTUBE_CHANNEL_URL, headers=headers, params=params)
    
    if response.status_code != 200:
        logger.error(f"YouTube channel info failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to get YouTube channel info"
        )
    
    data = response.json()
    items = data.get("items", [])
    
    if not items:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No YouTube channel found for this account"
        )
    
    channel = items[0]
    snippet = channel.get("snippet", {})
    
    return {
        "channel_id": channel.get("id"),
        "channel_name": snippet.get("title"),
        "channel_avatar": snippet.get("thumbnails", {}).get("default", {}).get("url")
    }


async def refresh_youtube_token(refresh_token: str) -> dict:
    """Refresh YouTube access token"""
    data = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.post(GOOGLE_TOKEN_URL, data=data)
    
    if response.status_code != 200:
        logger.error(f"YouTube token refresh failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to refresh YouTube token"
        )
    
    return response.json()


async def revoke_youtube_token(token: str) -> bool:
    """Revoke YouTube OAuth token"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                GOOGLE_REVOKE_URL,
                params={"token": token}
            )
        return response.status_code == 200
    except Exception as e:
        logger.warning(f"Failed to revoke YouTube token: {e}")
        return False


# =============================================================================
# YouTube Connection Endpoints
# =============================================================================

@router.post("/youtube/connect", response_model=YouTubeConnectionPublic)
async def connect_youtube_channel(
    request: YouTubeConnectRequest,
    session: SessionDep,
    current_user: CurrentUser
) -> YouTubeConnectionPublic:
    """
    Connect YouTube channel to existing user account.
    
    Exchanges OAuth code for tokens and stores the connection.
    
    **Validates: Requirements 2.2, 2.3, 11.4**
    """
    # Check if user already has a YouTube connection
    existing = session.exec(
        select(YouTubeConnection).where(YouTubeConnection.user_id == current_user.id)
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "ALREADY_CONNECTED",
                "message": "YouTube channel already connected. Disconnect first to connect a different channel."
            }
        )
    
    # Exchange code for tokens
    token_data = await exchange_youtube_code_for_tokens(request.code, request.redirect_uri)
    
    access_token = token_data["access_token"]
    refresh_token = token_data.get("refresh_token", "")
    expires_in = token_data.get("expires_in", 3600)
    
    # Log token data for debugging (without exposing actual tokens)
    logger.info(f"YouTube OAuth token exchange - has_access_token: {bool(access_token)}, has_refresh_token: {bool(refresh_token)}, expires_in: {expires_in}")
    
    # CRITICAL: Fail if no refresh token received
    # Google only returns refresh_token on first authorization. If user previously authorized,
    # they must revoke access at https://myaccount.google.com/permissions first.
    if not refresh_token:
        logger.error(
            f"No refresh_token received from Google OAuth for user {current_user.email}. "
            "User must revoke access at https://myaccount.google.com/permissions and reconnect."
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "NO_REFRESH_TOKEN",
                "message": "YouTube authorization incomplete. Please go to https://myaccount.google.com/permissions, find 'Athleo' and click 'Remove Access', then try connecting again."
            }
        )
    
    # Get channel info
    channel_info = await get_youtube_channel_info(access_token)
    
    # Create YouTube connection
    youtube_connection = YouTubeConnection(
        user_id=current_user.id,
        channel_id=channel_info["channel_id"],
        channel_name=channel_info["channel_name"],
        channel_avatar=channel_info["channel_avatar"],
        access_token=access_token,
        refresh_token=refresh_token,
        token_expires_at=datetime.now() + timedelta(seconds=expires_in),
        scopes="youtube.readonly"
    )
    
    session.add(youtube_connection)
    session.commit()
    session.refresh(youtube_connection)
    
    logger.info(f"YouTube connected for user {current_user.email}: {channel_info['channel_name']}")
    
    return YouTubeConnectionPublic(
        channel_id=youtube_connection.channel_id,
        channel_name=youtube_connection.channel_name,
        channel_avatar=youtube_connection.channel_avatar,
        connected=True
    )


@router.delete("/youtube/disconnect")
async def disconnect_youtube_channel(
    session: SessionDep,
    current_user: CurrentUser
) -> Message:
    """
    Disconnect YouTube channel and revoke tokens.
    
    **Validates: Requirements 2.5, 9.5**
    """
    # Find existing connection
    connection = session.exec(
        select(YouTubeConnection).where(YouTubeConnection.user_id == current_user.id)
    ).first()
    
    if not connection:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No YouTube channel connected"
        )
    
    # Revoke tokens (best effort)
    await revoke_youtube_token(connection.access_token)
    
    # Delete connection
    session.delete(connection)
    session.commit()
    
    logger.info(f"YouTube disconnected for user {current_user.email}")
    
    return Message(message="YouTube channel disconnected successfully")


@router.get("/youtube/connection")
async def get_youtube_connection(
    session: SessionDep,
    current_user: CurrentUser
) -> YouTubeConnectionPublic | None:
    """
    Get current user's YouTube connection status.
    
    **Validates: Requirements 2.4**
    """
    connection = session.exec(
        select(YouTubeConnection).where(YouTubeConnection.user_id == current_user.id)
    ).first()
    
    if not connection:
        return None
    
    return YouTubeConnectionPublic(
        channel_id=connection.channel_id,
        channel_name=connection.channel_name,
        channel_avatar=connection.channel_avatar,
        connected=True
    )


# =============================================================================
# YouTube Data API Endpoints
# =============================================================================

@router.get("/youtube/video-info/{video_id}", response_model=YouTubeVideoInfo)
async def get_video_info(
    video_id: str,
    session: SessionDep
) -> YouTubeVideoInfo:
    """
    Get video metadata including license type.
    
    Uses API key (no user auth required).
    
    **Validates: Requirements 3.1, 3.2, 3.3**
    """
    # Check if API key is configured
    api_key = settings.YOUTUBE_API_KEY
    if not api_key:
        logger.warning("YOUTUBE_API_KEY not configured, falling back to GOOGLE_CLIENT_ID")
        api_key = settings.GOOGLE_CLIENT_ID
    
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="YouTube API is not configured"
        )
    
    # Use API key for public video info
    params = {
        "part": "snippet,status",
        "id": video_id,
        "key": api_key
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.get(YOUTUBE_VIDEOS_URL, params=params)
    
    if response.status_code != 200:
        logger.error(f"YouTube video info failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VIDEO_NOT_FOUND",
                "message": "Video not found. Please check the URL."
            }
        )
    
    data = response.json()
    items = data.get("items", [])
    
    if not items:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "VIDEO_NOT_FOUND",
                "message": "Video not found. Please check the URL."
            }
        )
    
    video = items[0]
    snippet = video.get("snippet", {})
    video_status = video.get("status", {})
    
    license_type = video_status.get("license", "youtube")
    is_creative_commons = license_type == "creativeCommon"
    
    return YouTubeVideoInfo(
        video_id=video_id,
        title=snippet.get("title", "Unknown"),
        channel_name=snippet.get("channelTitle", "Unknown"),
        license=license_type,
        is_downloadable=is_creative_commons,  # CC videos are always downloadable
        requires_ownership=not is_creative_commons  # Standard license requires ownership
    )


@router.get("/youtube/verify-ownership/{video_id}", response_model=OwnershipVerificationResult)
async def verify_video_ownership(
    video_id: str,
    session: SessionDep,
    current_user: CurrentUser
) -> OwnershipVerificationResult:
    """
    Check if user owns the specified YouTube video.
    
    Gets user's uploads playlist and checks if video exists there.
    
    **Validates: Requirements 4.3, 4.4**
    """
    # Get user's YouTube connection
    connection = session.exec(
        select(YouTubeConnection).where(YouTubeConnection.user_id == current_user.id)
    ).first()
    
    if not connection:
        return OwnershipVerificationResult(
            video_id=video_id,
            is_owner=False,
            error="YouTube channel not connected. Please connect your YouTube channel first."
        )
    
    # Check if token needs refresh
    if connection.token_expires_at < datetime.now():
        # Check if we have a refresh token
        if not connection.refresh_token:
            logger.error(f"Cannot refresh YouTube token for user {current_user.id}: no refresh_token stored")
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="YouTube connection is missing refresh token. Please disconnect and reconnect your YouTube channel. You may need to revoke access at https://myaccount.google.com/permissions first."
            )
        
        try:
            token_data = await refresh_youtube_token(connection.refresh_token)
            connection.access_token = token_data["access_token"]
            connection.token_expires_at = datetime.now() + timedelta(
                seconds=token_data.get("expires_in", 3600)
            )
            session.add(connection)
            session.commit()
            logger.info(f"Successfully refreshed YouTube token for user {current_user.id}")
        except Exception as e:
            logger.error(f"Failed to refresh token for user {current_user.id}: {e}")
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="YouTube authentication expired. Please disconnect and reconnect your YouTube channel."
            )
    
    # Get user's channel to find uploads playlist
    headers = {"Authorization": f"Bearer {connection.access_token}"}
    
    try:
        # Get channel's contentDetails to find uploads playlist
        async with httpx.AsyncClient() as client:
            response = await client.get(
                YOUTUBE_CHANNEL_URL,
                headers=headers,
                params={"part": "contentDetails", "mine": "true"}
            )
        
        if response.status_code != 200:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="Failed to access YouTube channel"
            )
        
        channel_data = response.json()
        items = channel_data.get("items", [])
        
        if not items:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="No YouTube channel found"
            )
        
        uploads_playlist_id = items[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        
        if not uploads_playlist_id:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="Could not find uploads playlist"
            )
        
        # Search for video in uploads playlist
        # Note: This is a simplified check - for large channels, pagination would be needed
        async with httpx.AsyncClient() as client:
            response = await client.get(
                YOUTUBE_PLAYLIST_ITEMS_URL,
                headers=headers,
                params={
                    "part": "contentDetails",
                    "playlistId": uploads_playlist_id,
                    "maxResults": 50,
                    "videoId": video_id
                }
            )
        
        if response.status_code != 200:
            # Try alternative: check if video's channel matches user's channel
            return await _verify_ownership_by_channel(video_id, connection, headers)
        
        playlist_data = response.json()
        playlist_items = playlist_data.get("items", [])
        
        # Check if video is in the uploads
        is_owner = any(
            item.get("contentDetails", {}).get("videoId") == video_id
            for item in playlist_items
        )
        
        if is_owner:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=True,
                channel_name=connection.channel_name
            )
        else:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                channel_name=None,
                error="This video is not in your YouTube uploads. You can only download videos you own. To download this video, you can use YouTube Studio if you have access, or contact the video owner for permission."
            )
        
    except Exception as e:
        logger.error(f"Ownership verification error: {e}")
        return OwnershipVerificationResult(
            video_id=video_id,
            is_owner=False,
            error="Failed to verify ownership"
        )


async def _verify_ownership_by_channel(
    video_id: str,
    connection: YouTubeConnection,
    headers: dict
) -> OwnershipVerificationResult:
    """Fallback: verify ownership by comparing video's channel with user's channel"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                YOUTUBE_VIDEOS_URL,
                headers=headers,
                params={"part": "snippet", "id": video_id}
            )
        
        if response.status_code != 200:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="Failed to get video info"
            )
        
        video_data = response.json()
        items = video_data.get("items", [])
        
        if not items:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                error="Video not found"
            )
        
        video_channel_id = items[0].get("snippet", {}).get("channelId")
        is_owner = video_channel_id == connection.channel_id
        
        if is_owner:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=True,
                channel_name=connection.channel_name
            )
        else:
            return OwnershipVerificationResult(
                video_id=video_id,
                is_owner=False,
                channel_name=None,
                error="This video is not in your YouTube uploads. You can only download videos you own. To download this video, you can use YouTube Studio if you have access, or contact the video owner for permission."
            )
        
    except Exception as e:
        logger.error(f"Channel-based ownership check failed: {e}")
        return OwnershipVerificationResult(
            video_id=video_id,
            is_owner=False,
            error="Failed to verify ownership"
        )


@router.get("/youtube/video-metadata/{video_id}", response_model=YouTubeVideoMetadata)
async def get_video_metadata(
    video_id: str,
) -> YouTubeVideoMetadata:
    """
    Get video metadata including file size and duration via yt-dlp.
    
    This endpoint uses yt-dlp to extract video metadata without downloading.
    Useful for frontend validation before upload.
    
    No authentication required - works with public videos.
    """
    import asyncio
    from app.tools.cloud_downloaders import YouTubeDownloader
    
    try:
        # Use yt-dlp to get video info
        downloader = YouTubeDownloader()
        loop = asyncio.get_event_loop()
        
        # Run in executor since yt-dlp is synchronous
        video_info = await loop.run_in_executor(
            None,
            lambda: downloader.get_video_info(f"https://www.youtube.com/watch?v={video_id}")
        )
        
        return YouTubeVideoMetadata(
            video_id=video_id,
            title=video_info.title,
            duration=video_info.duration,
            filesize=video_info.filesize,
            width=video_info.width,
            height=video_info.height,
            format_ext=video_info.ext
        )
        
    except ValueError as e:
        logger.error(f"YouTube metadata extraction failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VIDEO_UNAVAILABLE",
                "message": str(e)
            }
        )
    except Exception as e:
        logger.error(f"YouTube metadata extraction error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "METADATA_ERROR",
                "message": "Failed to extract video metadata"
            }
        )
