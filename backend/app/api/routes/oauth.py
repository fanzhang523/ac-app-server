"""OAuth authentication endpoints for TikTok and Google"""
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

# Google OAuth constants
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"


router = APIRouter()


class OAuthTokenRequest(BaseModel):
    """Request model for OAuth token exchange"""
    code: str
    redirect_uri: str
    code_verifier: str | None = None  # Required for TikTok PKCE flow
    state: str | None = None  # For CSRF validation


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
    
    logger.info(f"TikTok token exchange - redirect_uri: {redirect_uri}")
    logger.info(f"TikTok token exchange - client_key: {settings.TIKTOK_CLIENT_KEY}")
    
    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers=headers, data=data)
    
    logger.info(f"TikTok token response status: {response.status_code}")
    logger.info(f"TikTok token response body: {response.text}")
    
    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Failed to exchange authorization code: {response.text}"
        )
    
    response_data = response.json()
    
    # TikTok v2 returns access_token directly
    access_token = response_data.get("access_token")
    if not access_token:
        logger.error(f"TikTok response missing access_token: {response_data}")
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


class OAuthStateResponse(BaseModel):
    """Response containing OAuth state parameter"""
    state: str


@router.get("/auth/oauth/state/{provider}")
async def get_oauth_state(provider: str) -> OAuthStateResponse:
    """
    Generate a secure state parameter for OAuth CSRF protection.
    
    The frontend should call this before redirecting to the OAuth provider,
    then include the returned state in the OAuth authorization URL.
    
    Args:
        provider: OAuth provider name ('google' or 'tiktok')
    
    Returns:
        OAuthStateResponse with the state parameter to use
    """
    if provider not in ["google", "tiktok"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid OAuth provider: {provider}"
        )
    
    state = security.generate_oauth_state(provider)
    return OAuthStateResponse(state=state)


@router.post("/auth/oauth/tiktok", response_model=Token | OAuthEmailRequired)
async def tiktok_oauth_authenticate(
    request: OAuthTokenRequest,
    session: SessionDep
) -> Token | OAuthEmailRequired:
    """
    Authenticate user via TikTok OAuth
    
    Steps:
    1. Validate CSRF state parameter
    2. Exchange authorization code for access token
    3. Get user info from TikTok
    4. Create or update user in database
    5. Generate JWT token
    """
    try:
        # Validate CSRF state parameter
        if request.state:
            try:
                security.validate_oauth_state(request.state, "tiktok")
            except ValueError as e:
                logger.warning(f"Invalid TikTok OAuth state: {e}")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid or expired state parameter. Please try again."
                )
        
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



# =============================================================================
# Google OAuth
# =============================================================================

class GoogleOAuthRequest(BaseModel):
    """Request model for Google OAuth token exchange"""
    code: str
    redirect_uri: str
    state: str


class GoogleUserInfo(BaseModel):
    """Google user data from API"""
    id: str
    email: str
    verified_email: bool = True
    name: str | None = None
    given_name: str | None = None
    family_name: str | None = None
    picture: str | None = None


async def exchange_google_code_for_token(code: str, redirect_uri: str) -> str:
    """Exchange Google authorization code for access token"""
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Google OAuth is not configured"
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
        logger.error(f"Google token exchange failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to exchange authorization code with Google"
        )
    
    token_data = response.json()
    access_token = token_data.get("access_token")
    
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token response from Google"
        )
    
    return access_token


async def get_google_user_info(access_token: str) -> GoogleUserInfo:
    """Get user info from Google API"""
    headers = {"Authorization": f"Bearer {access_token}"}
    
    async with httpx.AsyncClient() as client:
        response = await client.get(GOOGLE_USERINFO_URL, headers=headers)
    
    if response.status_code != 200:
        logger.error(f"Google userinfo failed: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Failed to get user info from Google"
        )
    
    user_data = response.json()
    return GoogleUserInfo(**user_data)


@router.post("/auth/oauth/google", response_model=Token)
async def google_oauth_authenticate(
    request: GoogleOAuthRequest,
    session: SessionDep
) -> Token:
    """
    Authenticate user via Google OAuth.
    
    Unlike TikTok, Google provides verified email directly, so no magic link
    is needed. The flow is:
    1. Validate CSRF state parameter
    2. Exchange authorization code for access token
    3. Get user info from Google (includes verified email)
    4. Create or link user account
    5. Return JWT token
    
    **Validates: Requirements 4.3, 6.1, 6.2, 6.3, 6.4**
    """
    try:
        # Validate CSRF state parameter
        try:
            security.validate_oauth_state(request.state, "google")
        except ValueError as e:
            logger.warning(f"Invalid OAuth state: {e}")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired state parameter. Please try again."
            )
        
        # Exchange code for access token
        access_token = await exchange_google_code_for_token(
            request.code,
            request.redirect_uri
        )
        
        # Get user info from Google
        google_user = await get_google_user_info(access_token)
        
        logger.info(f"Google OAuth for user: {google_user.email}")
        
        # Check if user exists by OAuth provider ID
        user = crud.get_user_by_oauth_provider(
            session=session,
            provider="google",
            provider_id=google_user.id
        )
        
        if user:
            # Existing OAuth user - generate token
            logger.info(f"Existing Google OAuth user: {user.email}")
        else:
            # Check if user exists by email
            user = crud.get_user_by_email(session=session, email=google_user.email)
            
            if user:
                # Link Google to existing account
                logger.info(f"Linking Google to existing user: {user.email}")
                
                # Check if already linked to another OAuth provider
                if user.oauth_provider and user.oauth_provider != "google":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"This account is already linked to {user.oauth_provider}"
                    )
                
                user.oauth_provider = "google"
                user.oauth_provider_id = google_user.id
                if google_user.picture:
                    user.avatar_url = google_user.picture
                session.add(user)
                session.commit()
                session.refresh(user)
            else:
                # Create new user - Google provides verified email
                logger.info(f"Creating new user from Google OAuth: {google_user.email}")
                
                display_name = google_user.name or google_user.email.split('@')[0]
                
                # Generate unique username
                username_base = display_name.lower().replace(' ', '_').replace('.', '_')
                # Remove any non-alphanumeric characters except underscore
                username_base = ''.join(c for c in username_base if c.isalnum() or c == '_')
                username = username_base
                counter = 1
                
                while crud.get_user_by_username(session=session, username=username):
                    username = f"{username_base}_{counter}"
                    counter += 1
                
                user_create = UserCreateOAuth(
                    email=google_user.email,
                    full_name=display_name,
                    is_verified=True,  # Google email is verified
                    oauth_provider="google",
                    oauth_provider_id=google_user.id,
                    avatar_url=google_user.picture,
                    username=username
                )
                
                user = crud.create_user_oauth(session=session, user_create=user_create)
        
        # Generate JWT token
        jwt_token = security.create_access_token(
            subject=user.id,
            expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        )
        
        return Token(access_token=jwt_token, token_type="bearer")
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Google OAuth error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Google OAuth authentication failed: {str(e)}"
        )
