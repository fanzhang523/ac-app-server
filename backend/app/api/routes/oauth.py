"""OAuth authentication endpoints for TikTok"""
from datetime import timedelta
from typing import Any, Dict
import httpx
import logging
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr

from app import crud
from app.api.deps import SessionDep
from app.core import security
from app.core.config import settings
from app.models import Token, UserCreateOAuth

logger = logging.getLogger(__name__)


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


class OAuthEmailRequired(BaseModel):
    """Response when email is required for OAuth"""
    requires_email: bool = True
    temp_token: str


class OAuthEmailSubmit(BaseModel):
    """Submit email for OAuth account linking"""
    email: EmailStr
    temp_token: str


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


@router.post("/auth/oauth/tiktok", response_model=Token | OAuthEmailRequired)
async def tiktok_oauth_authenticate(
    request: OAuthTokenRequest,
    session: SessionDep
) -> Token | OAuthEmailRequired:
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
            # TikTok doesn't provide email in v2 API - need to collect it
            # Create a temporary token with TikTok user info
            temp_token = security.create_access_token(
                subject=f"oauth_temp:{tiktok_user.open_id}",
                expires_delta=timedelta(minutes=10),
                additional_claims={
                    "oauth_provider": "tiktok",
                    "display_name": tiktok_user.display_name,
                    "avatar_url": tiktok_user.avatar_large,
                    "type": "oauth_temp"
                }
            )
            
            return OAuthEmailRequired(
                requires_email=True,
                temp_token=temp_token
            )
        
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


@router.post("/auth/oauth/submit-email")
async def submit_oauth_email(
    request: OAuthEmailSubmit,
    session: SessionDep
) -> Dict[str, Any]:
    """Submit email for OAuth account linking and send magic link"""
    logger.info(f"OAuth email submission for {request.email}")
    try:
        # Decode the temporary token
        payload = security.decode_token(request.temp_token)
        
        if payload.get("type") != "oauth_temp":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token type"
            )
        
        # Extract OAuth info from token
        oauth_provider_id = payload["sub"].replace("oauth_temp:", "")
        oauth_provider = payload.get("oauth_provider", "tiktok")
        display_name = payload.get("display_name", "")
        avatar_url = payload.get("avatar_url")
        
        # Check if user exists with this email
        existing_user = crud.get_user_by_email(session=session, email=request.email)
        
        logger.info(f"OAuth email submission for {request.email}, existing_user: {existing_user is not None}")
        
        if existing_user:
            # User exists - send magic link to verify ownership
            magic_token = security.create_access_token(
                subject=request.email,
                expires_delta=timedelta(hours=1),
                additional_claims={
                    "type": "oauth_magic_link",
                    "oauth_provider": oauth_provider,
                    "oauth_provider_id": oauth_provider_id,
                    "action": "link_existing"
                }
            )
            
            # Send magic link email
            from app.utils import send_email
            # Send magic link email
            from app.utils import send_email
            # Send user directly to frontend with the magic token
            frontend_url = settings.FRONTEND_URL or f"https://{settings.DOMAIN}"
            magic_link = f"{frontend_url}/auth/oauth/verify?token={magic_token}"
            
            email_content = f"""
            <p>Hi there,</p>
            <p>Click the link below to complete linking your {oauth_provider.title()} account to Athleo:</p>
            <p><a href="{magic_link}" style="background-color: #f9560e; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px; display: inline-block;">Complete {oauth_provider.title()} Login</a></p>
            <p>This link expires in 1 hour.</p>
            <p>If you didn't try to log in with {oauth_provider.title()}, you can safely ignore this email.</p>
            """
            
            try:
                logger.info(f"Sending magic link email to {request.email}")
                send_email(
                    email_to=request.email,
                    subject=f"Complete your {oauth_provider.title()} login to Athleo",
                    html_content=email_content
                )
                logger.info(f"Email sent successfully to {request.email}")
            except Exception as e:
                logger.error(f"Failed to send email: {str(e)}")
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to send email: {str(e)}"
                )
            
            return {"status": "magic_link_sent", "email": request.email}
        else:
            # New user - also send magic link for email verification
            magic_token = security.create_access_token(
                subject=request.email,
                expires_delta=timedelta(hours=1),
                additional_claims={
                    "type": "oauth_magic_link",
                    "oauth_provider": oauth_provider,
                    "oauth_provider_id": oauth_provider_id,
                    "display_name": display_name,
                    "avatar_url": avatar_url,
                    "action": "create_new"
                }
            )
            
            # Send magic link email
            from app.utils import send_email
            # Send magic link email
            from app.utils import send_email
            # Send user directly to frontend with the magic token
            frontend_url = settings.FRONTEND_URL or f"https://{settings.DOMAIN}"
            magic_link = f"{frontend_url}/auth/oauth/verify?token={magic_token}"
            
            email_content = f"""
            <p>Hi there,</p>
            <p>Click the link below to complete your {oauth_provider.title()} login to Athleo:</p>
            <p><a href="{magic_link}" style="background-color: #f9560e; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px; display: inline-block;">Verify Email & Complete Signup</a></p>
            <p>This link expires in 1 hour.</p>
            <p>If you didn't try to sign up with {oauth_provider.title()}, you can safely ignore this email.</p>
            """
            
            try:
                logger.info(f"Sending magic link email to new user {request.email}")
                send_email(
                    email_to=request.email,
                    subject=f"Verify your email for Athleo",
                    html_content=email_content
                )
                logger.info(f"Email sent successfully to new user {request.email}")
            except Exception as e:
                logger.error(f"Failed to send email: {str(e)}")
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to send email: {str(e)}"
                )
            
            return {"status": "magic_link_sent", "email": request.email}
            
    except Exception as e:
        logger.error(f"Error in OAuth submit email: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )


@router.get("/auth/oauth/verify", response_model=Token)
async def verify_oauth_magic_link(
    token: str,
    session: SessionDep
) -> Token:
    """Verify magic link and complete OAuth account linking"""
    try:
        # Decode the magic link token
        payload = security.decode_token(token)
        
        if payload.get("type") != "oauth_magic_link":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token type"
            )
        
        email = payload["sub"]
        oauth_provider = payload.get("oauth_provider")
        oauth_provider_id = payload.get("oauth_provider_id")
        action = payload.get("action", "link_existing")
        
        if action == "create_new":
            # Create new user
            display_name = payload.get("display_name", email.split('@')[0])
            avatar_url = payload.get("avatar_url")
            
            # Generate unique username
            username_base = display_name.lower().replace(' ', '_')
            username = username_base
            counter = 1
            
            while crud.get_user_by_username(session=session, username=username):
                username = f"{username_base}_{counter}"
                counter += 1
            
            user_create = UserCreateOAuth(
                email=email,
                full_name=display_name,
                is_verified=True,  # Verified via magic link
                oauth_provider=oauth_provider,
                oauth_provider_id=oauth_provider_id,
                avatar_url=avatar_url,
                username=username
            )
            
            user = crud.create_user_oauth(session=session, user_create=user_create)
        else:
            # Link existing user
            user = crud.get_user_by_email(session=session, email=email)
            
            if not user:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="User not found"
                )
            
            # Check if already linked to another OAuth provider
            if user.oauth_provider and user.oauth_provider != oauth_provider:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"This account is already linked to {user.oauth_provider}"
                )
            
            # Link the OAuth account
            user.oauth_provider = oauth_provider
            user.oauth_provider_id = oauth_provider_id
            session.add(user)
            session.commit()
            session.refresh(user)
        
        # Generate access token
        access_token = security.create_access_token(
            subject=user.id,
            expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        )
        
        # Return token as JSON for frontend to handle
        return Token(access_token=access_token, token_type="bearer")
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired magic link"
        )