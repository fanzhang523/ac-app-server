"""
PO Token Service for YouTube authenticated downloads.

This service generates and caches Proof of Origin (PO) tokens required for
YouTube video downloads. PO tokens are used to bypass YouTube's bot detection.

The service uses the youtube-po-token-generator Node.js tool and caches
tokens in Redis with a 12-hour TTL.

IMPORTANT: PO tokens are REQUIRED for production downloads. Without a valid
PO token, YouTube will block downloads from cloud/datacenter IPs.
"""
import json
import subprocess
import asyncio
from datetime import datetime, timedelta
from typing import Optional
import logging
from pydantic import BaseModel
import redis

from app.core.config import settings

logger = logging.getLogger(__name__)

# Retry configuration
MAX_RETRIES = 3
INITIAL_RETRY_DELAY = 2  # seconds
MAX_RETRY_DELAY = 10  # seconds


class POToken(BaseModel):
    """PO Token data model"""
    token: str
    visitor_data: str
    expires_at: datetime
    
    def is_valid(self) -> bool:
        """Check if token is still valid (not expired)"""
        return datetime.now() < self.expires_at


class POTokenService:
    """
    Server-side PO token generation for YouTube downloads.
    
    Uses youtube-po-token-generator (Node.js) to generate tokens.
    Tokens are cached in Redis with a 12-hour TTL.
    
    **Validates: Requirements 5.1, 5.2, 5.3**
    """
    
    CACHE_KEY = "youtube:po_token"
    CACHE_TTL_SECONDS = 43200  # 12 hours
    
    def __init__(self, redis_client: Optional[redis.StrictRedis] = None):
        """
        Initialize PO Token service.
        
        Args:
            redis_client: Optional Redis client. If not provided, creates one.
        """
        self.redis = redis_client or self._init_redis()
    
    def _init_redis(self) -> redis.StrictRedis:
        """Initialize Redis connection"""
        try:
            use_ssl = settings.ENVIRONMENT != "local"
            logger.info(f"[POTokenService] Connecting to Redis at {settings.REDIS_HOST}:{settings.REDIS_PORT}")
            return redis.StrictRedis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                db=settings.REDIS_DB,
                password=settings.REDIS_PASSWORD,
                ssl=use_ssl,
                socket_timeout=5,
                socket_connect_timeout=5,
                retry_on_timeout=True
            )
        except Exception as e:
            logger.error(f"[POTokenService] Failed to connect to Redis: {e}")
            raise
    
    async def get_token(self) -> POToken:
        """
        Get a valid PO token, from cache or generate new.
        
        Returns:
            POToken: Valid PO token with visitor data
            
        Raises:
            RuntimeError: If token generation fails
            
        **Validates: Requirements 5.2, 5.3**
        """
        # Try to get from cache first
        cached = await self._get_cached_token()
        if cached and cached.is_valid():
            logger.debug("[POTokenService] Using cached PO token")
            return cached
        
        # Generate new token
        logger.info("[POTokenService] Generating new PO token")
        token = await self.generate_token()
        
        # Cache the new token
        await self._cache_token(token)
        
        return token
    
    async def generate_token(self) -> POToken:
        """
        Generate a new PO token using youtube-po-token-generator with retry logic.
        
        This calls the Node.js tool via subprocess. Retries on failure with
        exponential backoff.
        
        Returns:
            POToken: Newly generated PO token
            
        Raises:
            RuntimeError: If generation fails after all retries
            
        **Validates: Requirements 5.1**
        """
        last_error = None
        
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                logger.info(f"[POTokenService] Generating PO token (attempt {attempt}/{MAX_RETRIES})")
                
                # Run the Node.js generator
                # The tool outputs JSON: {"visitorData": "...", "poToken": "..."}
                result = await asyncio.get_event_loop().run_in_executor(
                    None,
                    self._run_generator
                )
                
                if not result:
                    raise RuntimeError("PO token generator returned empty result")
                
                # Parse the JSON output
                data = json.loads(result)
                
                if "poToken" not in data or "visitorData" not in data:
                    raise RuntimeError(f"Invalid generator output: {result}")
                
                # Create token with 12-hour expiry
                expires_at = datetime.now() + timedelta(seconds=self.CACHE_TTL_SECONDS)
                
                token = POToken(
                    token=data["poToken"],
                    visitor_data=data["visitorData"],
                    expires_at=expires_at
                )
                
                logger.info(f"[POTokenService] Successfully generated PO token on attempt {attempt}")
                return token
                
            except json.JSONDecodeError as e:
                last_error = RuntimeError(f"Failed to parse PO token generator output: {e}")
                logger.warning(f"[POTokenService] Attempt {attempt} failed - JSON parse error: {e}")
            except RuntimeError as e:
                last_error = e
                logger.warning(f"[POTokenService] Attempt {attempt} failed: {e}")
            except Exception as e:
                last_error = RuntimeError(f"PO token generation failed: {e}")
                logger.warning(f"[POTokenService] Attempt {attempt} failed with unexpected error: {e}")
            
            # Calculate retry delay with exponential backoff
            if attempt < MAX_RETRIES:
                delay = min(INITIAL_RETRY_DELAY * (2 ** (attempt - 1)), MAX_RETRY_DELAY)
                logger.info(f"[POTokenService] Retrying in {delay} seconds...")
                await asyncio.sleep(delay)
        
        # All retries exhausted
        logger.error(f"[POTokenService] All {MAX_RETRIES} attempts failed. Last error: {last_error}")
        raise last_error or RuntimeError("PO token generation failed after all retries")
    
    def _run_generator(self) -> str:
        """
        Run the youtube-po-token-generator Node.js tool.
        
        Returns:
            str: JSON output from the generator
            
        Raises:
            RuntimeError: If the tool fails or is not installed
        """
        try:
            # Try to run the generator
            result = subprocess.run(
                ["youtube-po-token-generator"],
                capture_output=True,
                text=True,
                timeout=60  # 60 second timeout
            )
            
            if result.returncode != 0:
                error_msg = result.stderr or "Unknown error"
                logger.error(f"[POTokenService] Generator failed: {error_msg}")
                raise RuntimeError(f"Generator failed: {error_msg}")
            
            return result.stdout.strip()
            
        except FileNotFoundError:
            logger.error("[POTokenService] youtube-po-token-generator not installed")
            raise RuntimeError(
                "youtube-po-token-generator is not installed. "
                "Install with: npm install -g youtube-po-token-generator"
            )
        except subprocess.TimeoutExpired:
            logger.error("[POTokenService] Generator timed out")
            raise RuntimeError("PO token generation timed out")
    
    async def _get_cached_token(self) -> Optional[POToken]:
        """
        Get cached token from Redis.
        
        Returns:
            Optional[POToken]: Cached token or None if not found/expired
        """
        try:
            cached_data = self.redis.get(self.CACHE_KEY)
            if not cached_data:
                return None
            
            data = json.loads(cached_data)
            token = POToken(
                token=data["token"],
                visitor_data=data["visitor_data"],
                expires_at=datetime.fromisoformat(data["expires_at"])
            )
            
            return token if token.is_valid() else None
            
        except Exception as e:
            logger.warning(f"[POTokenService] Failed to get cached token: {e}")
            return None
    
    async def _cache_token(self, token: POToken) -> None:
        """
        Cache token in Redis.
        
        Args:
            token: POToken to cache
        """
        try:
            data = {
                "token": token.token,
                "visitor_data": token.visitor_data,
                "expires_at": token.expires_at.isoformat()
            }
            
            self.redis.setex(
                self.CACHE_KEY,
                self.CACHE_TTL_SECONDS,
                json.dumps(data)
            )
            
            logger.debug("[POTokenService] Token cached successfully")
            
        except Exception as e:
            logger.warning(f"[POTokenService] Failed to cache token: {e}")
            # Don't raise - caching failure shouldn't break the flow
    
    async def invalidate_token(self) -> None:
        """
        Invalidate the cached token.
        
        Called when a download fails due to bot detection,
        forcing a new token to be generated on next request.
        
        **Validates: Requirements 5.3**
        """
        try:
            self.redis.delete(self.CACHE_KEY)
            logger.info("[POTokenService] Token invalidated")
        except Exception as e:
            logger.warning(f"[POTokenService] Failed to invalidate token: {e}")


# Global instance
_po_token_service: Optional[POTokenService] = None


def get_po_token_service() -> POTokenService:
    """
    Get or create the global PO token service instance.
    
    Returns:
        POTokenService: Global service instance
    """
    global _po_token_service
    if _po_token_service is None:
        _po_token_service = POTokenService()
    return _po_token_service
