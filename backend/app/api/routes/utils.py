from fastapi import APIRouter, Depends, Request
from pydantic.networks import EmailStr

from app.api.deps import get_current_active_superuser
from app.models import Message
from app.utils import generate_test_email, send_email
from app.core.config import settings

router = APIRouter()


@router.post(
    "/test-email/",
    dependencies=[Depends(get_current_active_superuser)],
    status_code=201,
)
def test_email(email_to: EmailStr) -> Message:
    """
    Test emails.
    """
    email_data = generate_test_email(email_to=email_to)
    send_email(
        email_to=email_to,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )
    return Message(message="Test email sent")


@router.get("/socket-io-debug/")
def socket_io_debug(request: Request) -> dict:
    """
    Debug Socket.IO configuration and CORS settings.
    """
    cors_origins = []
    if settings.BACKEND_CORS_ORIGINS:
        cors_origins = [str(origin).strip("/") for origin in settings.BACKEND_CORS_ORIGINS]
    
    # Get request headers for debugging
    origin = request.headers.get("origin", "Not provided")
    referer = request.headers.get("referer", "Not provided")
    user_agent = request.headers.get("user-agent", "Not provided")
    
    return {
        "message": "Socket.IO debug information",
        "cors_origins_configured": cors_origins,
        "cors_fallback": "Allow all (*)" if not cors_origins else "Restricted to configured origins",
        "domain": settings.DOMAIN,
        "environment": settings.ENVIRONMENT,
        "server_host": settings.server_host,
        "request_info": {
            "origin": origin,
            "referer": referer,
            "user_agent": user_agent,
            "client_ip": request.client.host if request.client else "Unknown"
        },
        "socket_io_endpoint": f"{settings.server_host}/socket.io/",
        "troubleshooting": {
            "cors_issue": "If CORS origins are configured, make sure your frontend domain is included",
            "protocol_issue": "Make sure you're using HTTPS in production",
            "path_issue": "Ensure Socket.IO client is connecting to /socket.io/ path"
        }
    }
