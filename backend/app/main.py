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
from app.tools.progress_handler import get_progress_handler
from app.socket_manager import sio, periodic_session_cleanup


def custom_generate_unique_id(route: APIRoute) -> str:
    return f"{route.tags[0]}-{route.name}"


if settings.SENTRY_DSN and settings.ENVIRONMENT != "local":
    sentry_sdk.init(dsn=str(settings.SENTRY_DSN), enable_tracing=True)

async def run_periodic_session_cleanup(interval_minutes: int = 45):
    """Run session cleanup periodically with improved error handling"""
    interval_seconds = interval_minutes * 60
    logger.info(f"Starting periodic session cleanup (every {interval_minutes} minutes)")
    
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            logger.debug("Running periodic session cleanup...")
            await periodic_session_cleanup()
            logger.debug("Session cleanup completed")
        except asyncio.CancelledError:
            logger.info("Session cleanup task cancelled")
            break
        except Exception as e:
            logger.error(f"Error in periodic session cleanup: {e}")
            # Continue running even if one cleanup fails
            await asyncio.sleep(60)  # Wait a minute before retrying

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager with improved error handling"""
    # Startup
    logger.info("Starting application...")
    
    # Initialize services
    progress_handler = get_progress_handler()
    background_tasks = []
    
    try:
        # Start background tasks
        consumer_task = asyncio.create_task(
            progress_handler.start_progress_consumer(),
            name="progress_consumer"
        )
        session_cleanup_task = asyncio.create_task(
            run_periodic_session_cleanup(),
            name="session_cleanup"
        )
        
        background_tasks.extend([consumer_task, session_cleanup_task])
        logger.info(f"Started {len(background_tasks)} background tasks")
        
        yield
        
    except Exception as e:
        logger.error(f"Error during application startup: {e}")
        raise
    finally:
        logger.info("Initiating graceful shutdown...")
        await _shutdown_background_tasks(background_tasks)
        logger.info("Application shutdown complete")

async def _shutdown_background_tasks(tasks: list, timeout: float = 30.0):
    """Gracefully shutdown background tasks with timeout"""
    if not tasks:
        return
    
    logger.info(f"Shutting down {len(tasks)} background tasks...")
    
    # Cancel all tasks
    for task in tasks:
        if not task.done():
            task.cancel()
            logger.debug(f"Cancelled task: {task.get_name()}")
    
    # Wait for tasks to complete with timeout
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=timeout
        )
        logger.info("All background tasks shutdown successfully")
    except asyncio.TimeoutError:
        logger.warning(f"Some tasks didn't shutdown within {timeout}s timeout")
        # Force completion
        for task in tasks:
            if not task.done():
                logger.warning(f"Force cancelling task: {task.get_name()}")
    except Exception as e:
        logger.error(f"Error during task shutdown: {e}")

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

# Integrate Socket.IO with FastAPI
app = socketio.ASGIApp(sio, other_asgi_app=app, socketio_path="/socket.io")