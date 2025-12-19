from datetime import datetime, timedelta
import secrets
from typing import Any

import jwt
from passlib.context import CryptContext

from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


ALGORITHM = "HS256"


def create_access_token(subject: str | Any, expires_delta: timedelta, additional_claims: dict | None = None) -> str:
    expire = datetime.utcnow() + expires_delta
    to_encode = {"exp": expire, "sub": str(subject)}
    if additional_claims:
        to_encode.update(additional_claims)
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def generate_api_key() -> str:
    return secrets.token_urlsafe(32)


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise ValueError("Token has expired")
    except Exception:
        raise ValueError("Invalid token")


# =============================================================================
# OAuth CSRF State Management
# =============================================================================

def generate_oauth_state(provider: str, redirect_path: str | None = None) -> str:
    """
    Generate a cryptographically secure state parameter for OAuth CSRF protection.
    
    The state is a JWT containing:
    - Random nonce for uniqueness
    - Provider name for validation
    - Optional redirect path for post-auth navigation
    - Expiration time (10 minutes)
    
    Args:
        provider: OAuth provider name (e.g., "google", "tiktok")
        redirect_path: Optional path to redirect after auth
    
    Returns:
        JWT state token
    """
    nonce = secrets.token_urlsafe(16)
    claims = {
        "type": "oauth_state",
        "provider": provider,
        "nonce": nonce,
    }
    if redirect_path:
        claims["redirect_path"] = redirect_path
    
    return create_access_token(
        subject=nonce,
        expires_delta=timedelta(minutes=10),
        additional_claims=claims
    )


def validate_oauth_state(state: str, expected_provider: str) -> dict:
    """
    Validate OAuth state parameter for CSRF protection.
    
    Args:
        state: The state parameter from OAuth callback
        expected_provider: The expected OAuth provider
    
    Returns:
        Decoded state payload if valid
    
    Raises:
        ValueError: If state is invalid, expired, or provider mismatch
    """
    try:
        payload = decode_token(state)
        
        if payload.get("type") != "oauth_state":
            raise ValueError("Invalid state type")
        
        if payload.get("provider") != expected_provider:
            raise ValueError(f"Provider mismatch: expected {expected_provider}")
        
        return payload
    except ValueError:
        raise
    except Exception:
        raise ValueError("Invalid OAuth state")
