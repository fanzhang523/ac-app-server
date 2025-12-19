# OAuth Implementation Guide

## Overview

This document describes the OAuth implementation for Athleo.ai, supporting multiple OAuth providers:
- **Google OAuth** - Direct authentication with verified email
- **TikTok OAuth** - Authentication with magic link email verification

## Architecture

### Flow Overview

1. **User clicks TikTok login** → Redirected to TikTok OAuth
2. **TikTok authenticates** → Returns to callback with auth code
3. **Backend exchanges code** → Gets TikTok user info (no email)
4. **Email capture required** → Frontend shows email form
5. **User submits email** → Backend sends magic link
6. **User clicks magic link** → Account created/linked

### Key Features

- **Secure email verification** using magic links
- **Handles missing emails** from TikTok OAuth
- **Account linking** for existing users
- **JWT-based temporary tokens** for state management
- **1-hour expiration** on magic links

## Setup Instructions

### Environment Variables

Add to `.env`:

```bash
# OAuth Configuration - Google
GOOGLE_CLIENT_ID=your_google_client_id
GOOGLE_CLIENT_SECRET=your_google_client_secret

# OAuth Configuration - TikTok
TIKTOK_CLIENT_KEY=your_client_key
TIKTOK_CLIENT_SECRET=your_client_secret

# URLs for OAuth redirects
BACKEND_URL=https://your-backend-ngrok.ngrok-free.dev  # Or production URL
FRONTEND_URL=https://your-frontend-ngrok.ngrok-free.dev  # Or production URL

# Email settings (local development)
SMTP_HOST=athleo-mailhog  # For local MailHog
SMTP_PORT=1025
EMAILS_FROM_EMAIL=noreply@athleo.ai
```

### Local Development Setup

1. **Start Docker services**:
   ```bash
   docker-compose -f docker-compose.local.yml up -d
   docker-compose -f docker-compose.mailhog.yml up -d
   ```

2. **Setup ngrok tunnels**:
   ```bash
   # In ngrok.yml, configure both tunnels
   authtoken: your_token
   tunnels:
     backend:
       addr: 8000
       proto: http
     frontend:
       addr: 5173
       proto: http
   
   # Start ngrok
   ngrok start --all
   ```

3. **Update TikTok app settings**:
   - Add frontend ngrok URL as redirect URI
   - Use sandbox for testing

4. **Access MailHog**:
   - Web UI: http://localhost:8025
   - SMTP: localhost:1025

## API Endpoints

### POST `/api/v1/auth/oauth/google`
Exchange Google authorization code for token. Google provides verified email, so no magic link is needed.

**Request:**
```json
{
  "code": "auth_code_from_google",
  "redirect_uri": "https://frontend/auth/callback",
  "state": "csrf_state_token"
}
```

**Response:**
```json
{
  "access_token": "jwt_token",
  "token_type": "bearer"
}
```

**Error Responses:**
- `400 Bad Request`: Invalid state parameter (CSRF protection)
- `401 Unauthorized`: Failed to exchange code or get user info
- `500 Internal Server Error`: Google OAuth not configured

### POST `/api/v1/auth/oauth/tiktok`
Exchange TikTok authorization code for token.

**Request:**
```json
{
  "code": "auth_code_from_tiktok",
  "redirect_uri": "https://frontend/auth/callback",
  "code_verifier": "pkce_verifier"  // Optional
}
```

**Response (existing user):**
```json
{
  "access_token": "jwt_token",
  "token_type": "bearer"
}
```

**Response (new user):**
```json
{
  "requires_email": true,
  "temp_token": "temporary_jwt_token"
}
```

### POST `/api/v1/auth/oauth/submit-email`
Submit email for OAuth account linking.

**Request:**
```json
{
  "email": "user@example.com",
  "temp_token": "temporary_jwt_token"
}
```

**Response:**
```json
{
  "status": "magic_link_sent",
  "email": "user@example.com"
}
```

### GET `/api/v1/auth/oauth/verify`
Verify magic link token.

**Query params:**
- `token`: Magic link JWT token

**Response:**
```json
{
  "access_token": "jwt_token",
  "token_type": "bearer"
}
```

## Frontend Implementation

### Key Components

1. **GoogleLoginButton** (`/components/auth/GoogleLoginButton.tsx`)
   - Initiates Google OAuth flow
   - Styled with Google branding

2. **TikTokLoginButton** (`/components/auth/TikTokLoginButton.tsx`)
   - Initiates TikTok OAuth flow
   - Styled with TikTok branding

3. **OAuthCallback** (`/auth/callback`)
   - Handles OAuth provider callbacks
   - Detects provider from stored state
   - Shows email capture form when needed (TikTok)
   - Displays loading animation

4. **OAuthVerify** (`/auth/oauth/verify`)
   - Handles magic link clicks (TikTok flow)
   - Exchanges magic token for access token
   - Redirects to dashboard

### OAuth Service Functions

```typescript
// Build Google OAuth URL
const authUrl = await buildGoogleAuthUrl();

// Build TikTok OAuth URL
const authUrl = await buildTikTokAuthUrl();

// Exchange code for token (works for both providers)
const token = await exchangeCodeForToken(provider, code, codeVerifier, state);

// Submit email for magic link (TikTok only)
const result = await submitOAuthEmail(email, tempToken);
```

### Frontend Environment Variables

Add to `.env`:
```bash
VITE_GOOGLE_CLIENT_ID=your_google_client_id
VITE_TIKTOK_CLIENT_KEY=your_tiktok_client_key
VITE_TIKTOK_REDIRECT_URI=http://localhost:5173/auth/callback
```

## Database Schema

Added OAuth fields to user table:
- `oauth_provider`: VARCHAR (e.g., "tiktok")
- `oauth_provider_id`: VARCHAR (provider's user ID)
- `avatar_url`: VARCHAR (optional profile picture)

## Security Considerations

1. **CSRF Protection**: 
   - State parameter validates OAuth responses
   - JWT-based state tokens with 10-minute expiration
   - Provider validation in state payload
2. **PKCE Support**: Ready for providers that require it
3. **Magic Link Security** (TikTok): 
   - JWT tokens with 1-hour expiration
   - One-time use enforcement
   - Email ownership verification
4. **Account Linking**: 
   - Prevents duplicate accounts
   - Blocks linking to accounts with different OAuth provider
5. **HTTPS Required**: All OAuth flows use HTTPS
6. **Data Minimization**: Only stores email, name, avatar_url, provider, provider_id

## Testing

### Unit Tests
- Frontend: 67 tests covering OAuth components
- Backend: 15 tests for OAuth endpoints

### Integration Testing
1. Test new user signup flow
2. Test existing user account linking
3. Test error scenarios (expired tokens, invalid emails)
4. Verify email delivery via MailHog

## Troubleshooting

### Common Issues

1. **"Network athleo-network not found"**
   - Start docker-compose.local.yml first
   - This creates the shared network

2. **Emails not sending**
   - Check MailHog is running: http://localhost:8025
   - Verify SMTP_HOST=athleo-mailhog in .env

3. **OAuth redirect fails**
   - Verify ngrok URLs in .env match running tunnels
   - Check TikTok app has correct redirect URI

4. **Magic link expired**
   - Links expire after 1 hour
   - User can request resend from email confirmation screen

### Debug Commands

```bash
# Check Docker networks
docker network ls | grep athleo

# Test email connectivity
docker exec ac-app-server_backend_1 python -c "
import smtplib
server = smtplib.SMTP('athleo-mailhog', 1025)
print('Connected!')
server.quit()
"

# View backend logs
docker logs ac-app-server_backend_1 --tail=50

# Check database
docker exec -it ac-app-server_db_1 psql -U postgres -d athleo_local
```

## Production Deployment

1. Set proper URLs in environment:
   ```bash
   BACKEND_URL=https://api.athleo.ai
   FRONTEND_URL=https://athleo.ai
   ```

2. Use production email service:
   ```bash
   SMTP_HOST=smtp.sendgrid.net
   SMTP_PORT=587
   SMTP_TLS=true
   SMTP_USER=apikey
   SMTP_PASSWORD=your_sendgrid_api_key
   ```

3. Update OAuth app settings:
   - Remove sandbox/test URLs
   - Add production redirect URIs

4. Enable monitoring:
   - Track magic link usage
   - Monitor OAuth success rates
   - Alert on email failures