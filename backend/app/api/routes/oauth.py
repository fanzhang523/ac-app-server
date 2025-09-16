"""OAuth authentication endpoints for TikTok"""
from datetime import timedelta
from typing import Any, Dict
import httpx
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, EmailStr

from app import crud
from app.api.deps import SessionDep
from app.core import security
from app.core.config import settings
from app.models import Token, UserCreateOAuth


router = APIRouter()


class OAuthTokenRequest(BaseModel):
    """Request model for OAuth token exchange"""
    code: str
    redirect_uri: str
    code_verifier: str | None = None  # Required for TikTok PKCE flow


class TikTokUserInfo(BaseModel):
    """TikTok user data from API"""
    open_id: str
    union_id: str | None = None
    display_name: str
    avatar_large: str | None = None
    email: str | None = None  # Email if user grants permission


async def exchange_code_for_token(
    code: str, 
    redirect_uri: str, 
    code_verifier: str | None = None
) -> str:
    """Exchange TikTok authorization code for access token using v2 API"""
    url = "https://open.tiktokapis.com/v2/oauth/token/"
    
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Cache-Control": "no-cache"
    }
    
    data = {
        "client_key": settings.TIKTOK_CLIENT_KEY,
        "client_secret": settings.TIKTOK_CLIENT_SECRET,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    
    # Add code_verifier if provided (required for PKCE)
    if code_verifier:
        data["code_verifier"] = code_verifier
    
    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers=headers, data=data)
    
    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Failed to exchange authorization code: {response.text}"
        )
    
    data = response.json()
    
    # TikTok v2 returns access_token directly
    access_token = data.get("access_token")
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token response from TikTok"
        )
    
    return access_token


async def get_tiktok_user_info(access_token: str) -> TikTokUserInfo:
    """Get user info from TikTok API v2"""
    url = "https://open.tiktokapis.com/v2/user/info/"
    
    headers = {
        "Authorization": f"Bearer {access_token}"
    }
    
    params = {
        "fields": "open_id,union_id,avatar_url,display_name"  # TikTok v2 doesn't provide email
    }
    
    async with httpx.AsyncClient() as client:
        response = await client.get(url, headers=headers, params=params)
    
    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Failed to get user info from TikTok: {response.text}"
        )
    
    data = response.json()
    user_info = data.get("data", {}).get("user", {})
    
    if not user_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user info response from TikTok"
        )
    
    # Map avatar_url to avatar_large for compatibility
    if user_info.get("avatar_url"):
        user_info["avatar_large"] = user_info["avatar_url"]
    
    return TikTokUserInfo(**user_info)


@router.post("/auth/oauth/tiktok", response_model=Token)
async def tiktok_oauth_authenticate(
    request: OAuthTokenRequest,
    session: SessionDep
) -> Token:
    """
    Authenticate user via TikTok OAuth
    
    Steps:
    1. Exchange authorization code for access token
    2. Get user info from TikTok
    3. Create or update user in database
    4. Generate JWT token
    """
    try:
        # Exchange code for access token
        access_token = await exchange_code_for_token(
            request.code, 
            request.redirect_uri, 
            request.code_verifier
        )
        
        # Get user info from TikTok
        tiktok_user = await get_tiktok_user_info(access_token)
        
        # Check if user exists by OAuth provider ID
        user = crud.get_user_by_oauth_provider(
            session=session,
            provider="tiktok",
            provider_id=tiktok_user.open_id
        )
        
        if not user:
            # TikTok doesn't provide email in v2 API
            if not tiktok_user.email:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="TikTok login requires an email address. Please sign up with email first, then link your TikTok account."
                )
            
            # TikTok provided an email, check if user exists with this email
            user = crud.get_user_by_email(session=session, email=tiktok_user.email)
            email_to_use = tiktok_user.email
            
            if user:
                # Existing user found by email - link OAuth account
                if user.oauth_provider and user.oauth_provider != "tiktok":
                    # User already linked to different OAuth provider
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"This email is already linked to {user.oauth_provider} login"
                    )
                
                # Update existing user with OAuth info
                user.oauth_provider = "tiktok"
                user.oauth_provider_id = tiktok_user.open_id
                if tiktok_user.avatar_large and not user.avatar_url:
                    user.avatar_url = tiktok_user.avatar_large
                session.add(user)
                session.commit()
                session.refresh(user)
            else:
                # Create new user
                # Generate unique username
                base_username = tiktok_user.display_name.lower().replace(' ', '_')
                username = base_username
                counter = 1
                while crud.get_user_by_username(session=session, username=username):
                    username = f"{base_username}_{counter}"
                    counter += 1
                
                user_create = UserCreateOAuth(
                    email=email_to_use,
                    full_name=tiktok_user.display_name,
                    is_verified=True,  # OAuth users are pre-verified
                    oauth_provider="tiktok",
                    oauth_provider_id=tiktok_user.open_id,
                    avatar_url=tiktok_user.avatar_large,
                    username=username
                )
                user = crud.create_user_oauth(session=session, user_create=user_create)
        
        # Generate JWT token
        access_token = security.create_access_token(
            subject=user.id,
            expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        )
        
        return Token(access_token=access_token, token_type="bearer")
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"OAuth authentication failed: {str(e)}"
        )