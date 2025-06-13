import asyncio
import sentry_sdk
from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from loguru import logger
import socketio

from app.api.main import api_router
from app.core.config import settings
from app.tools.progress_handler import start_progress_consumer
from app.socket_manager import sio, periodic_session_cleanup


def custom_generate_unique_id(route: APIRoute) -> str:
    return f"{route.tags[0]}-{route.name}"


if settings.SENTRY_DSN and settings.ENVIRONMENT != "local":
    sentry_sdk.init(dsn=str(settings.SENTRY_DSN), enable_tracing=True)

async def run_periodic_session_cleanup():
    """Run session cleanup every 45 minutes"""
    while True:
        try:
            await asyncio.sleep(45 * 60) 
            await periodic_session_cleanup()
        except asyncio.CancelledError:
            logger.info("Session cleanup task cancelled")
            break
        except Exception as e:
            logger.error(f"Error in periodic session cleanup: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting application...")
    consumer_task = asyncio.create_task(start_progress_consumer())
    session_cleanup_task = asyncio.create_task(run_periodic_session_cleanup())
    
    try:
        yield
    finally:
        # Shutdown
        logger.info("Shutting down background tasks...")
        
        # Cancel progress consumer
        consumer_task.cancel()
        try:
            await consumer_task
        except asyncio.CancelledError:
            logger.info("Progress consumer cancelled successfully")
        except Exception as e:
            logger.error(f"Error during consumer shutdown: {e}")
        
        # Cancel session cleanup task
        session_cleanup_task.cancel()
        try:
            await session_cleanup_task
        except asyncio.CancelledError:
            logger.info("Session cleanup task cancelled successfully")
        except Exception as e:
            logger.error(f"Error during session cleanup shutdown: {e}")
        
        logger.info("Application shutdown complete")

app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    generate_unique_id_function=custom_generate_unique_id,
    lifespan=lifespan
)

# Set all CORS enabled origins
if settings.BACKEND_CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            str(origin).strip("/") for origin in settings.BACKEND_CORS_ORIGINS
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(api_router, prefix=settings.API_V1_STR)

# Important: Create the ASGI app LAST to ensure Socket.IO gets priority over middleware
# This ensures Socket.IO handles its own CORS for /socket.io/* paths
socket_app = socketio.ASGIApp(sio, other_asgi_app=app, socketio_path="socket.io")

# The final app is the Socket.IO ASGI app
app = socket_app