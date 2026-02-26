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
    """Run session cleanup periodically"""
    interval_seconds = interval_minutes * 60
    
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await periodic_session_cleanup()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in periodic session cleanup: {e}")
            await asyncio.sleep(60)


async def run_periodic_trial_downgrade(interval_minutes: int = 60):
    """Downgrade users whose free trial has expired (tier 2 -> tier 1).

    Trial end is determined by:
    - trial_ends_at if explicitly set (manual override), OR
    - signup_dt + 7 days (default)
    """
    from datetime import datetime, timedelta
    from sqlalchemy import or_, and_
    from sqlmodel import Session, select, col
    from app.core.db import engine
    from app.models import User

    interval_seconds = interval_minutes * 60

    while True:
        try:
            await asyncio.sleep(interval_seconds)
            now = datetime.now()
            default_cutoff = now - timedelta(days=7)
            with Session(engine) as session:
                expired_users = session.exec(
                    select(User).where(
                        User.tier == 2,
                        User.product_id == None,  # noqa: E711
                        or_(
                            and_(User.trial_ends_at != None, col(User.trial_ends_at) < now),  # noqa: E711
                            and_(User.trial_ends_at == None, col(User.signup_dt) < default_cutoff),  # noqa: E711
                        ),
                    )
                ).all()
                if expired_users:
                    for user in expired_users:
                        user.tier = 1
                        session.add(user)
                    session.commit()
                    logger.info(f"Trial downgrade: {len(expired_users)} user(s) downgraded to tier 1")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in periodic trial downgrade: {e}")
            await asyncio.sleep(60)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager"""
    logger.info("Starting application...")
    
    progress_handler = get_progress_handler()
    background_tasks = []
    
    try:
        consumer_task = asyncio.create_task(
            progress_handler.start_progress_consumer(),
            name="progress_consumer"
        )
        session_cleanup_task = asyncio.create_task(
            run_periodic_session_cleanup(),
            name="session_cleanup"
        )
        trial_downgrade_task = asyncio.create_task(
            run_periodic_trial_downgrade(),
            name="trial_downgrade"
        )
        
        background_tasks.extend([consumer_task, session_cleanup_task, trial_downgrade_task])
        
        yield
        
    finally:
        # Shutdown background tasks
        for task in background_tasks:
            if not task.done():
                task.cancel()
        
        if background_tasks:
            await asyncio.gather(*background_tasks, return_exceptions=True)
        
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

# Integrate Socket.IO with FastAPI
fastapi_app = app
socket_app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app, socketio_path="/socket.io")
app = socket_app
