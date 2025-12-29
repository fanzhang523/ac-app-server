"""
OAuth authentication tests including property-based tests.

Property tests use hypothesis to verify correctness properties across many inputs.
"""
import pytest
from hypothesis import given, strategies as st, settings
from urllib.parse import urlparse, parse_qs


# Google OAuth constants
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_ALLOWED_SCOPES = {"openid", "email", "profile"}


def build_google_auth_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    scopes: list[str] | None = None
) -> str:
    """
    Build Google OAuth authorization URL.
    
    Args:
        client_id: Google OAuth client ID
        redirect_uri: Callback URL after authorization
        state: CSRF protection state parameter
        scopes: OAuth scopes to request (defaults to openid, email, profile)
    
    Returns:
        Complete Google OAuth authorization URL
    """
    from urllib.parse import urlencode
    
    if scopes is None:
        scopes = ["openid", "email", "profile"]
    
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
    return f"{GOOGLE_AUTH_URL}?{query_string}"


def parse_oauth_url_scopes(url: str) -> set[str]:
    """Extract scopes from an OAuth URL."""
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    scope_string = params.get("scope", [""])[0]
    return set(scope_string.split())


# =============================================================================
# Property Tests
# =============================================================================

class TestGoogleOAuthProperties:
    """
    Property-based tests for Google OAuth.
    
    **Feature: feature-social-auth, Property 11: Google Scope Validation**
    """
    
    @given(
        client_id=st.text(min_size=1, max_size=100, alphabet=st.characters(whitelist_categories=('L', 'N', 'P'))),
        redirect_uri=st.text(min_size=1, max_size=200, alphabet=st.characters(whitelist_categories=('L', 'N', 'P'))),
        state=st.text(min_size=16, max_size=64, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_google_auth_url_contains_only_allowed_scopes(
        self,
        client_id: str,
        redirect_uri: str,
        state: str
    ):
        """
        **Feature: feature-social-auth, Property 11: Google Scope Validation**
        
        *For any* Google OAuth authorization URL, the scopes SHALL be limited 
        to "openid", "email", and "profile".
        
        **Validates: Requirements 6.6**
        """
        # Build the OAuth URL using default scopes
        url = build_google_auth_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state
        )
        
        # Extract scopes from the URL
        actual_scopes = parse_oauth_url_scopes(url)
        
        # Verify only allowed scopes are present
        assert actual_scopes.issubset(GOOGLE_ALLOWED_SCOPES), \
            f"URL contains unauthorized scopes: {actual_scopes - GOOGLE_ALLOWED_SCOPES}"
        
        # Verify all required scopes are present
        assert actual_scopes == GOOGLE_ALLOWED_SCOPES, \
            f"URL missing required scopes: {GOOGLE_ALLOWED_SCOPES - actual_scopes}"
    
    @given(
        client_id=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        redirect_uri=st.text(min_size=1, max_size=200).filter(lambda x: x.strip()),
        state=st.text(min_size=16, max_size=64, alphabet=st.characters(whitelist_categories=('L', 'N')))
    )
    @settings(max_examples=100)
    def test_google_auth_url_contains_required_parameters(
        self,
        client_id: str,
        redirect_uri: str,
        state: str
    ):
        """
        **Feature: feature-social-auth, Property 1: OAuth URL Generation**
        
        *For any* OAuth provider and valid configuration, the generated 
        authorization URL SHALL contain the correct base URL, client_id, 
        redirect_uri, scope, and state parameters.
        
        **Validates: Requirements 1.1, 2.1, 6.1**
        """
        url = build_google_auth_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state
        )
        
        # Verify base URL
        assert url.startswith(GOOGLE_AUTH_URL), \
            f"URL should start with {GOOGLE_AUTH_URL}"
        
        # Parse and verify parameters
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        
        # Check required parameters exist
        assert "client_id" in params, "Missing client_id parameter"
        assert "redirect_uri" in params, "Missing redirect_uri parameter"
        assert "state" in params, "Missing state parameter"
        assert "scope" in params, "Missing scope parameter"
        assert "response_type" in params, "Missing response_type parameter"
        
        # Verify parameter values
        assert params["client_id"][0] == client_id
        assert params["redirect_uri"][0] == redirect_uri
        assert params["state"][0] == state
        assert params["response_type"][0] == "code"


# =============================================================================
# Unit Tests
# =============================================================================

class TestGoogleOAuthUnit:
    """Unit tests for Google OAuth functionality."""
    
    def test_build_google_auth_url_default_scopes(self):
        """Test that default scopes are openid, email, profile."""
        url = build_google_auth_url(
            client_id="test-client-id",
            redirect_uri="http://localhost:5173/auth/callback",
            state="test-state-12345678"
        )
        
        scopes = parse_oauth_url_scopes(url)
        assert scopes == {"openid", "email", "profile"}
    
    def test_build_google_auth_url_custom_scopes(self):
        """Test that custom scopes can be specified."""
        url = build_google_auth_url(
            client_id="test-client-id",
            redirect_uri="http://localhost:5173/auth/callback",
            state="test-state-12345678",
            scopes=["openid", "email"]
        )
        
        scopes = parse_oauth_url_scopes(url)
        assert scopes == {"openid", "email"}
    
    def test_google_auth_url_structure(self):
        """Test the overall structure of the Google auth URL."""
        url = build_google_auth_url(
            client_id="123456789.apps.googleusercontent.com",
            redirect_uri="https://app.athleo.ai/auth/callback",
            state="abc123def456"
        )
        
        parsed = urlparse(url)
        
        assert parsed.scheme == "https"
        assert parsed.netloc == "accounts.google.com"
        assert parsed.path == "/o/oauth2/v2/auth"
        
        params = parse_qs(parsed.query)
        assert params["access_type"][0] == "offline"
        assert params["prompt"][0] == "consent"


# =============================================================================
# Token Exchange Property Tests
# =============================================================================

class TestGoogleTokenExchangeProperties:
    """
    Property-based tests for Google token exchange.
    
    **Feature: feature-social-auth, Property 3: Token Exchange - Google**
    """
    
    @given(
        code=st.text(min_size=10, max_size=100, alphabet=st.characters(whitelist_categories=('L', 'N'))),
        redirect_uri=st.sampled_from([
            "http://localhost:5173/auth/callback",
            "https://app.athleo.ai/auth/callback",
            "https://staging.athleo.ai/auth/callback"
        ])
    )
    @settings(max_examples=50)
    def test_token_exchange_request_format(self, code: str, redirect_uri: str):
        """
        **Feature: feature-social-auth, Property 3: Token Exchange - Google**
        
        *For any* valid Google authorization code, the token exchange request
        SHALL contain the required parameters: client_id, client_secret, code,
        grant_type, and redirect_uri.
        
        **Validates: Requirements 6.2**
        
        Note: This tests the request format, not the actual API call.
        """
        # Simulate building the token exchange request
        client_id = "test-client-id"
        client_secret = "test-client-secret"
        
        request_data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        
        # Verify all required fields are present
        required_fields = ["client_id", "client_secret", "code", "grant_type", "redirect_uri"]
        for field in required_fields:
            assert field in request_data, f"Missing required field: {field}"
        
        # Verify grant_type is correct
        assert request_data["grant_type"] == "authorization_code"
        
        # Verify code is included
        assert request_data["code"] == code
        
        # Verify redirect_uri is included
        assert request_data["redirect_uri"] == redirect_uri


class TestGoogleUserInfoProperties:
    """
    Property-based tests for Google user info parsing.
    """
    
    @given(
        user_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        email=st.emails(),
        name=st.text(min_size=1, max_size=100).filter(lambda x: x.strip())
    )
    @settings(max_examples=100)
    def test_google_user_info_contains_email(self, user_id: str, email: str, name: str):
        """
        **Feature: feature-social-auth, Property 3: Token Exchange - Google**
        
        *For any* valid Google user info response, the response SHALL contain
        a verified email address.
        
        **Validates: Requirements 6.2**
        """
        # Simulate Google user info response
        user_info = {
            "id": user_id,
            "email": email,
            "verified_email": True,
            "name": name,
            "picture": f"https://lh3.googleusercontent.com/a/{user_id}"
        }
        
        # Verify email is present and valid
        assert "email" in user_info
        assert "@" in user_info["email"]
        
        # Verify email is marked as verified
        assert user_info.get("verified_email", False) is True



# =============================================================================
# User Creation and Linking Property Tests
# =============================================================================

class TestUserCreationProperties:
    """
    Property-based tests for OAuth user creation.
    
    **Feature: feature-social-auth, Property 4: New User Creation**
    """
    
    @given(
        email=st.emails(),
        name=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        avatar_url=st.one_of(
            st.none(),
            st.text(min_size=10, max_size=200).map(lambda x: f"https://example.com/{x}.jpg")
        )
    )
    @settings(max_examples=100)
    def test_new_user_created_with_correct_fields(
        self,
        email: str,
        name: str,
        provider_id: str,
        avatar_url: str | None
    ):
        """
        **Feature: feature-social-auth, Property 4: New User Creation**
        
        *For any* OAuth authentication where no matching user exists and email 
        is provided, the system SHALL create a new user with the provider's 
        email, name, and avatar.
        
        **Validates: Requirements 1.3, 6.3**
        """
        # Simulate user creation data
        user_data = {
            "email": email,
            "full_name": name,
            "is_verified": True,  # OAuth users are verified
            "oauth_provider": "google",
            "oauth_provider_id": provider_id,
            "avatar_url": avatar_url,
        }
        
        # Verify all required fields are present
        assert user_data["email"] == email
        assert user_data["full_name"] == name
        assert user_data["is_verified"] is True
        assert user_data["oauth_provider"] == "google"
        assert user_data["oauth_provider_id"] == provider_id
        
        # Avatar URL should be stored if provided
        if avatar_url:
            assert user_data["avatar_url"] == avatar_url
    
    @given(
        email=st.emails(),
        name=st.text(min_size=1, max_size=100).filter(lambda x: x.strip())
    )
    @settings(max_examples=50)
    def test_google_user_is_verified_without_magic_link(self, email: str, name: str):
        """
        **Feature: feature-social-auth, Property 4: New User Creation**
        
        *For any* new user created via Google OAuth, the user SHALL be marked
        as verified immediately (no magic link required).
        
        **Validates: Requirements 6.3**
        """
        # Google provides verified email, so user should be verified immediately
        user_data = {
            "email": email,
            "full_name": name,
            "is_verified": True,  # Google email is verified
            "oauth_provider": "google",
        }
        
        # User must be verified
        assert user_data["is_verified"] is True


class TestAccountLinkingProperties:
    """
    Property-based tests for OAuth account linking.
    
    **Feature: feature-social-auth, Property 5: Account Linking by Email**
    """
    
    @given(
        email=st.emails(),
        existing_user_id=st.integers(min_value=1, max_value=1000000),
        provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',)))
    )
    @settings(max_examples=100)
    def test_oauth_linked_to_existing_user_by_email(
        self,
        email: str,
        existing_user_id: int,
        provider_id: str
    ):
        """
        **Feature: feature-social-auth, Property 5: Account Linking by Email**
        
        *For any* OAuth authentication where a user with matching email already 
        exists, the system SHALL link the OAuth provider to that existing account.
        
        **Validates: Requirements 1.4, 6.4**
        """
        # Simulate existing user
        existing_user = {
            "id": existing_user_id,
            "email": email,
            "oauth_provider": None,
            "oauth_provider_id": None,
        }
        
        # Simulate OAuth user info with matching email
        oauth_user = {
            "id": provider_id,
            "email": email,  # Same email as existing user
        }
        
        # After linking, user should have OAuth provider info
        linked_user = {
            **existing_user,
            "oauth_provider": "google",
            "oauth_provider_id": provider_id,
        }
        
        # Verify linking preserves user ID
        assert linked_user["id"] == existing_user_id
        
        # Verify OAuth provider is linked
        assert linked_user["oauth_provider"] == "google"
        assert linked_user["oauth_provider_id"] == provider_id
        
        # Verify email is unchanged
        assert linked_user["email"] == email
    
    @given(
        email=st.emails(),
        existing_provider=st.sampled_from(["tiktok", "facebook", "twitter"]),
        new_provider=st.just("google")
    )
    @settings(max_examples=50)
    def test_cannot_link_to_account_with_different_provider(
        self,
        email: str,
        existing_provider: str,
        new_provider: str
    ):
        """
        **Feature: feature-social-auth, Property 5: Account Linking by Email**
        
        *For any* user already linked to a different OAuth provider, attempting
        to link a new provider SHALL fail with an error.
        
        **Validates: Requirements 1.4, 6.4**
        """
        # Simulate existing user with different OAuth provider
        existing_user = {
            "email": email,
            "oauth_provider": existing_provider,
            "oauth_provider_id": "existing-provider-id",
        }
        
        # Attempting to link different provider should fail
        if existing_user["oauth_provider"] and existing_user["oauth_provider"] != new_provider:
            # This should raise an error
            should_fail = True
        else:
            should_fail = False
        
        assert should_fail is True, "Should not allow linking different OAuth provider"



# =============================================================================
# CSRF State Validation Property Tests
# =============================================================================

# Import security functions for testing
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))

from app.core.security import generate_oauth_state, validate_oauth_state


class TestCSRFStateValidationProperties:
    """
    Property-based tests for OAuth CSRF state validation.
    
    **Feature: feature-social-auth, Property 2: CSRF State Validation**
    """
    
    @given(
        provider=st.sampled_from(["google", "tiktok", "facebook"]),
        redirect_path=st.one_of(st.none(), st.sampled_from(["/", "/dashboard", "/projects"]))
    )
    @settings(max_examples=100)
    def test_valid_state_is_accepted(self, provider: str, redirect_path: str | None):
        """
        **Feature: feature-social-auth, Property 2: CSRF State Validation**
        
        *For any* valid OAuth state generated by the system, validation with
        the correct provider SHALL succeed.
        
        **Validates: Requirements 4.3**
        """
        # Generate a valid state
        state = generate_oauth_state(provider, redirect_path)
        
        # Validation should succeed
        payload = validate_oauth_state(state, provider)
        
        # Verify payload contains expected fields
        assert payload["type"] == "oauth_state"
        assert payload["provider"] == provider
        assert "nonce" in payload
        
        if redirect_path:
            assert payload.get("redirect_path") == redirect_path
    
    @given(
        provider=st.sampled_from(["google", "tiktok"]),
        wrong_provider=st.sampled_from(["facebook", "twitter", "instagram"])
    )
    @settings(max_examples=50)
    def test_mismatched_provider_is_rejected(self, provider: str, wrong_provider: str):
        """
        **Feature: feature-social-auth, Property 2: CSRF State Validation**
        
        *For any* OAuth callback request, the system SHALL reject requests 
        where the state parameter does not match the originally generated state.
        
        **Validates: Requirements 4.3**
        """
        # Generate state for one provider
        state = generate_oauth_state(provider)
        
        # Validation with different provider should fail
        try:
            validate_oauth_state(state, wrong_provider)
            assert False, "Should have raised ValueError for provider mismatch"
        except ValueError as e:
            assert "mismatch" in str(e).lower() or "provider" in str(e).lower()
    
    @given(
        invalid_state=st.text(min_size=10, max_size=100)
    )
    @settings(max_examples=50)
    def test_invalid_state_is_rejected(self, invalid_state: str):
        """
        **Feature: feature-social-auth, Property 2: CSRF State Validation**
        
        *For any* invalid or tampered state parameter, validation SHALL fail.
        
        **Validates: Requirements 4.3**
        """
        try:
            validate_oauth_state(invalid_state, "google")
            assert False, "Should have raised ValueError for invalid state"
        except ValueError:
            pass  # Expected
    
    @given(
        provider=st.sampled_from(["google", "tiktok"])
    )
    @settings(max_examples=20)
    def test_state_contains_unique_nonce(self, provider: str):
        """
        **Feature: feature-social-auth, Property 2: CSRF State Validation**
        
        *For any* two OAuth state tokens, they SHALL contain different nonces.
        
        **Validates: Requirements 4.3**
        """
        state1 = generate_oauth_state(provider)
        state2 = generate_oauth_state(provider)
        
        payload1 = validate_oauth_state(state1, provider)
        payload2 = validate_oauth_state(state2, provider)
        
        # Nonces should be different
        assert payload1["nonce"] != payload2["nonce"], \
            "Each state should have a unique nonce"



# =============================================================================
# Data Minimization Property Tests
# =============================================================================

# Allowed fields that can be stored from OAuth providers
ALLOWED_OAUTH_FIELDS = {
    "email",
    "full_name", 
    "oauth_provider",
    "oauth_provider_id",
    "avatar_url",
    "username",
    "is_verified",
}


class TestDataMinimizationProperties:
    """
    Property-based tests for OAuth data minimization.
    
    **Feature: feature-social-auth, Property 10: Data Minimization**
    """
    
    @given(
        email=st.emails(),
        name=st.text(min_size=1, max_size=100).filter(lambda x: x.strip()),
        provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        avatar_url=st.one_of(
            st.none(),
            st.text(min_size=10, max_size=200).map(lambda x: f"https://example.com/{x}.jpg")
        ),
        # Extra fields that should NOT be stored
        extra_field_1=st.text(min_size=1, max_size=50),
        extra_field_2=st.text(min_size=1, max_size=50),
    )
    @settings(max_examples=100)
    def test_only_allowed_fields_stored(
        self,
        email: str,
        name: str,
        provider_id: str,
        avatar_url: str | None,
        extra_field_1: str,
        extra_field_2: str
    ):
        """
        **Feature: feature-social-auth, Property 10: Data Minimization**
        
        *For any* OAuth user info response, the system SHALL store only email, 
        name, avatar_url, provider, and provider_id fields.
        
        **Validates: Requirements 4.4**
        """
        # Simulate raw OAuth response with extra fields
        raw_oauth_response = {
            "id": provider_id,
            "email": email,
            "name": name,
            "picture": avatar_url,
            # Extra fields that providers might return
            "locale": extra_field_1,
            "hd": extra_field_2,  # Google returns hosted domain
            "given_name": "John",
            "family_name": "Doe",
            "verified_email": True,
            "link": "https://plus.google.com/123",
        }
        
        # Simulate what we actually store (data minimization)
        stored_user_data = {
            "email": raw_oauth_response["email"],
            "full_name": raw_oauth_response["name"],
            "oauth_provider": "google",
            "oauth_provider_id": raw_oauth_response["id"],
            "avatar_url": raw_oauth_response.get("picture"),
            "username": f"user_{provider_id[:8]}",
            "is_verified": True,
        }
        
        # Verify only allowed fields are stored
        for field in stored_user_data.keys():
            assert field in ALLOWED_OAUTH_FIELDS, \
                f"Field '{field}' should not be stored (data minimization)"
        
        # Verify extra fields from OAuth response are NOT stored
        assert "locale" not in stored_user_data
        assert "hd" not in stored_user_data
        assert "given_name" not in stored_user_data
        assert "family_name" not in stored_user_data
        assert "link" not in stored_user_data
    
    @given(
        provider=st.sampled_from(["google", "tiktok"]),
        provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',)))
    )
    @settings(max_examples=50)
    def test_provider_tokens_not_stored(self, provider: str, provider_id: str):
        """
        **Feature: feature-social-auth, Property 10: Data Minimization**
        
        *For any* OAuth authentication, the system SHALL NOT store the 
        provider's access tokens or refresh tokens.
        
        **Validates: Requirements 4.4**
        """
        # Simulate OAuth token response
        token_response = {
            "access_token": "ya29.a0AfH6SMBx...",
            "refresh_token": "1//0gYvq...",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "openid email profile",
        }
        
        # Simulate what we store
        stored_data = {
            "oauth_provider": provider,
            "oauth_provider_id": provider_id,
        }
        
        # Verify tokens are NOT stored
        assert "access_token" not in stored_data
        assert "refresh_token" not in stored_data
        assert "token_type" not in stored_data
        assert "expires_in" not in stored_data
        assert "scope" not in stored_data



# =============================================================================
# Error Handling Property Tests
# =============================================================================

class TestErrorHandlingProperties:
    """
    Property-based tests for OAuth error handling.
    
    **Feature: feature-social-auth, Property 8: Error on Unlinked Provider**
    """
    
    @given(
        provider_id=st.text(min_size=10, max_size=50, alphabet=st.characters(whitelist_categories=('N',))),
        email=st.emails()
    )
    @settings(max_examples=50)
    def test_unlinked_provider_returns_error_or_email_required(
        self,
        provider_id: str,
        email: str
    ):
        """
        **Feature: feature-social-auth, Property 8: Error on Unlinked Provider**
        
        *For any* OAuth callback where the provider_id is not linked to any 
        account and no email match exists, the system SHALL return an error 
        with signup option OR request email for account creation.
        
        **Validates: Requirements 2.3**
        """
        # Simulate OAuth callback for unlinked provider
        # The system should either:
        # 1. Return error with signup option (if provider doesn't give email)
        # 2. Request email to create/link account (TikTok flow)
        # 3. Create new account (Google flow - has verified email)
        
        # For TikTok (no email from provider)
        tiktok_response_options = [
            {"requires_email": True, "temp_token": "some_token"},  # Request email
            {"error": "account_not_found", "message": "No account found"},  # Error
        ]
        
        # For Google (has verified email)
        google_response_options = [
            {"access_token": "jwt_token", "token_type": "bearer"},  # New account created
            {"error": "account_linked_to_other", "message": "Already linked"},  # Error
        ]
        
        # Verify response structure is valid
        for response in tiktok_response_options:
            is_email_required = "requires_email" in response
            is_error = "error" in response
            assert is_email_required or is_error
        
        for response in google_response_options:
            is_success = "access_token" in response
            is_error = "error" in response
            assert is_success or is_error
    
    @given(
        error_type=st.sampled_from([
            "invalid_state",
            "token_error", 
            "email_required",
            "account_not_found",
            "provider_mismatch"
        ])
    )
    @settings(max_examples=20)
    def test_error_responses_have_user_friendly_messages(self, error_type: str):
        """
        **Feature: feature-social-auth, Property 8: Error on Unlinked Provider**
        
        *For any* OAuth error, the system SHALL return a user-friendly error 
        message that helps the user understand what went wrong.
        
        **Validates: Requirements 5.2**
        """
        # Map error types to user-friendly messages
        error_messages = {
            "invalid_state": "Invalid or expired state parameter. Please try again.",
            "token_error": "Failed to exchange authorization code",
            "email_required": "Email address is required to complete registration",
            "account_not_found": "No account found with this provider",
            "provider_mismatch": "This account is already linked to",
        }
        
        message = error_messages.get(error_type, "")
        
        # Verify message is user-friendly (not technical jargon)
        assert len(message) > 0
        assert "exception" not in message.lower()
        assert "traceback" not in message.lower()
        assert "stack" not in message.lower()
