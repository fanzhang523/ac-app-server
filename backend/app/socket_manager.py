import socketio
import urllib.parse
from typing import Dict, Set
from loguru import logger
from sqlmodel import Session, select
from app.core.db import engine
from app.models import Comment, CommentCreate, Project
from datetime import datetime, timedelta
from app.core.config import settings

# Create Socket.IO server with proper CORS configuration
cors_origins = []
if settings.BACKEND_CORS_ORIGINS:
    cors_origins = [str(origin).strip("/") for origin in settings.BACKEND_CORS_ORIGINS]

# Log CORS origins for debugging
logger.info(f"Socket.IO CORS origins configured: {cors_origins}")

# Use Redis manager to share rooms across instances/workers
def _build_redis_url() -> str:
    use_ssl = settings.ENVIRONMENT != "local" or settings.REDIS_HOST.endswith("windows.net")
    scheme = "rediss" if use_ssl else "redis"
    password = urllib.parse.quote(settings.REDIS_PASSWORD or "")
    auth = f":{password}@" if password else ""
    return f"{scheme}://{auth}{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"

redis_manager = socketio.AsyncRedisManager(_build_redis_url())

# Use "*" to allow all origins if list is empty, or use the configured origins
# For local development, we need to ensure localhost origins are included
sio = socketio.AsyncServer(
    client_manager=redis_manager,
    cors_allowed_origins="*" if not cors_origins else cors_origins,
    async_mode='asgi',
    logger=True,
    engineio_logger=True,
    cors_credentials=True,
    allow_upgrades=True,
    max_http_buffer_size=1000000
)

# In-memory storage for active connections
project_rooms: Dict[str, Set[str]] = {}  # project_id -> set of session_ids
user_sessions: Dict[str, Dict[str, any]] = {}  # session_id -> {user_name, last_activity, project_id}
SESSION_TIMEOUT_MINUTES = 35  # Session timeout in minutes


class CommentSocketManager:
    @staticmethod
    def create_comment_response(comment) -> dict:
        """Create standardized comment response object"""
        return {
            'id': comment.id,
            'text': comment.text,
            'timestamp': comment.timestamp,
            'authorName': comment.author_name,
            'authorAvatar': comment.author_avatar,
            'projectId': comment.project_id,
            'createdAt': comment.created_at.isoformat(),
            'isPinned': comment.timestamp is not None  # Derived from timestamp
        }

    @staticmethod
    async def validate_session(sid: str) -> bool:
        """Validate if session is still active and not expired"""
        if sid not in user_sessions:
            return False
        
        session_data = user_sessions[sid]
        last_activity = session_data.get('last_activity')
        
        if not last_activity:
            return False
        
        # Check if session has expired
        if datetime.now() - last_activity > timedelta(minutes=SESSION_TIMEOUT_MINUTES):
            # Session expired, clean it up
            await CommentSocketManager.cleanup_expired_session(sid)
            return False
        
        # Update last activity
        session_data['last_activity'] = datetime.now()
        return True

    @staticmethod
    async def cleanup_expired_session(sid: str):
        """Clean up expired session"""
        try:
            if sid in user_sessions:
                session_data = user_sessions[sid]
                project_id = session_data.get('project_id')
                user_name = session_data.get('user_name', 'Anonymous')
                
                # Remove from project room
                if project_id:
                    await CommentSocketManager.leave_project_room(sid, project_id)
                
                # Remove session
                del user_sessions[sid]
                
                logger.info(f"Cleaned up expired session for {user_name} ({sid})")
                
        except Exception as e:
            logger.error(f"Error cleaning up expired session: {e}")

    @staticmethod
    async def emit_session_invalid(sid: str, reason: str = "Session expired"):
        """Emit session invalid event to client"""
        await sio.emit('session-invalid', {
            'error': reason,
            'timestamp': datetime.now().isoformat()
        }, room=sid)
        logger.warning(f"Session invalid emitted to {sid}: {reason}")

    @staticmethod
    async def validate_and_emit_if_invalid(sid: str) -> bool:
        """Validate session and emit invalid event if needed. Returns True if valid."""
        if not await CommentSocketManager.validate_session(sid):
            await CommentSocketManager.emit_session_invalid(sid, "Session expired or invalid")
            return False
        return True

    @staticmethod
    async def join_project_room(sid: str, project_id: str, user_name: str = "Anonymous"):
        """Add user to project room"""
        try:
            # Verify project exists
            with Session(engine) as session:
                project = session.exec(select(Project).where(Project.id == project_id)).first()
                if not project:
                    await sio.emit('connection-error', {'error': 'Project not found'}, room=sid)
                    return False

            # Add to room
            await sio.enter_room(sid, f"project_{project_id}")
            
            # Track in memory with session data
            if project_id not in project_rooms:
                project_rooms[project_id] = set()
            project_rooms[project_id].add(sid)
            
            # Store session data
            user_sessions[sid] = {
                'user_name': user_name,
                'project_id': project_id,
                'last_activity': datetime.now(),
                'joined_at': datetime.now()
            }
            
            # Notify others in the room
            await sio.emit(
                'user-joined', 
                {'user_id': sid, 'user_name': user_name, 'timestamp': datetime.now().isoformat()},
                room=f"project_{project_id}",
                skip_sid=sid
            )
            
            logger.info(f"User {user_name} ({sid}) joined project {project_id}")
            return True
            
        except Exception as e:
            logger.error(f"Error joining project room: {e}")
            await sio.emit('connection-error', {'error': 'Failed to join project'}, room=sid)
            return False

    @staticmethod
    async def leave_project_room(sid: str, project_id: str):
        """Remove user from project room"""
        try:
            session_data = user_sessions.get(sid, {})
            user_name = session_data.get('user_name', "Anonymous")
            
            # Remove from room
            await sio.leave_room(sid, f"project_{project_id}")
            
            # Clean up tracking
            if project_id in project_rooms:
                project_rooms[project_id].discard(sid)
                if not project_rooms[project_id]:  # Remove empty room
                    del project_rooms[project_id]
            
            if sid in user_sessions:
                del user_sessions[sid]
            
            # Notify others in the room
            await sio.emit(
                'user-left', 
                {'user_id': sid, 'user_name': user_name, 'timestamp': datetime.now().isoformat()},
                room=f"project_{project_id}",
                skip_sid=sid
            )
            
            logger.info(f"User {user_name} ({sid}) left project {project_id}")
            
        except Exception as e:
            logger.error(f"Error leaving project room: {e}")

    @staticmethod
    async def add_comment(sid: str, comment_data: dict):
        """Add new comment and broadcast to project room"""
        try:
            # Validate session first
            if not await CommentSocketManager.validate_and_emit_if_invalid(sid):
                return

            with Session(engine) as session:
                # Create comment
                comment = Comment(
                    text=comment_data['text'],
                    timestamp=comment_data.get('timestamp'),  # Can be None for general comments
                    author_name=comment_data['authorName'],
                    author_avatar=comment_data.get('authorAvatar'),
                    project_id=comment_data['projectId'],
                    created_at=datetime.now()
                )
                
                session.add(comment)
                session.commit()
                session.refresh(comment)
                
                # Broadcast to project room using standardized response
                comment_response = CommentSocketManager.create_comment_response(comment)
                
                await sio.emit(
                    'comment-added',
                    comment_response,
                    room=f"project_{comment_data['projectId']}"
                )
                
                logger.info(f"Comment added by {comment.author_name} to project {comment.project_id}")
                
        except Exception as e:
            logger.error(f"Error adding comment: {e}")
            await sio.emit('connection-error', {'error': 'Failed to add comment'}, room=sid)

    @staticmethod
    async def delete_comment(sid: str, comment_id: str):
        """Delete comment and broadcast to project room"""
        try:
            # Validate session first
            if not await CommentSocketManager.validate_and_emit_if_invalid(sid):
                return

            with Session(engine) as session:
                comment = session.exec(select(Comment).where(Comment.id == comment_id)).first()
                if not comment:
                    await sio.emit('connection-error', {'error': 'Comment not found'}, room=sid)
                    return
                
                project_id = comment.project_id
                session.delete(comment)
                session.commit()
                
                # Broadcast to project room
                await sio.emit(
                    'comment-deleted',
                    {'comment_id': comment_id},
                    room=f"project_{project_id}"
                )
                
                logger.info(f"Comment {comment_id} deleted from project {project_id}")
                
        except Exception as e:
            logger.error(f"Error deleting comment: {e}")
            await sio.emit('connection-error', {'error': 'Failed to delete comment'}, room=sid)

    @staticmethod
    async def get_project_comments(project_id: str, sid: str = None):
        """Get all comments for a project"""
        try:
            # Validate session if sid provided
            if sid and not await CommentSocketManager.validate_and_emit_if_invalid(sid):
                return []

            with Session(engine) as session:
                comments = session.exec(
                    select(Comment)
                    .where(Comment.project_id == project_id)
                    .order_by(Comment.created_at)
                ).all()
                
                return [CommentSocketManager.create_comment_response(comment) for comment in comments]
                
        except Exception as e:
            logger.error(f"Error fetching comments: {e}")
            return []

    @staticmethod
    async def cleanup_expired_sessions():
        """Periodic cleanup of expired sessions"""
        try:
            current_time = datetime.now()
            expired_sessions = []
            
            for sid, session_data in user_sessions.items():
                last_activity = session_data.get('last_activity')
                if last_activity and current_time - last_activity > timedelta(minutes=SESSION_TIMEOUT_MINUTES):
                    expired_sessions.append(sid)
            
            for sid in expired_sessions:
                await CommentSocketManager.cleanup_expired_session(sid)
                
            if expired_sessions:
                logger.info(f"Cleaned up {len(expired_sessions)} expired sessions")
                
        except Exception as e:
            logger.error(f"Error during session cleanup: {e}")


# Initialize manager
socket_manager = CommentSocketManager()


class UploadProgressManager:
    """Manager for emitting upload progress events via Socket.IO"""
    
    # Track active upload rooms: upload_id -> set of session_ids
    upload_rooms: Dict[str, Set[str]] = {}
    
    # Track completed uploads for late-joining clients: upload_id -> completion_data
    # This solves the race condition where upload completes before client joins room
    completed_uploads: Dict[str, dict] = {}
    
    # Track errored uploads: upload_id -> error_data
    errored_uploads: Dict[str, dict] = {}
    
    @staticmethod
    async def emit_upload_progress(upload_id: str, bytes_uploaded: int, total_bytes: int, percentage: float):
        """Emit upload progress to all clients subscribed to this upload"""
        logger.info(f"[UploadProgressManager] emit_upload_progress called: {upload_id} - {percentage}%")
        await sio.emit(
            'upload-progress',
            {
                'upload_id': upload_id,
                'bytes_uploaded': bytes_uploaded,
                'total_bytes': total_bytes,
                'percentage': round(percentage, 1),
                'timestamp': datetime.now().isoformat()
            },
            room=f"upload_{upload_id}"
        )
        logger.info(f"[UploadProgressManager] emit_upload_progress completed: {upload_id} - {percentage}%")
    
    @staticmethod
    async def emit_upload_started(upload_id: str, filename: str, total_bytes: int = 0):
        """Emit upload started event"""
        await sio.emit(
            'upload-started',
            {
                'upload_id': upload_id,
                'filename': filename,
                'total_bytes': total_bytes,
                'timestamp': datetime.now().isoformat()
            },
            room=f"upload_{upload_id}"
        )
        logger.info(f"Upload started: {upload_id} - {filename}")
    
    @staticmethod
    async def emit_upload_complete(upload_id: str, video_id: str, video_info: dict):
        """Emit upload complete event with video info and store for late-joining clients"""
        completion_data = {
            'upload_id': upload_id,
            'video_id': video_id,
            'video_info': video_info,
            'timestamp': datetime.now().isoformat()
        }
        
        # Store completion data for late-joining clients (race condition fix)
        UploadProgressManager.completed_uploads[upload_id] = completion_data
        logger.info(f"Upload complete stored: {upload_id} -> video {video_id}")
        
        # Emit to room (may be empty if client hasn't joined yet)
        await sio.emit('upload-complete', completion_data, room=f"upload_{upload_id}")
        logger.info(f"Upload complete emitted to room: {upload_id}")
    
    @staticmethod
    async def emit_upload_error(upload_id: str, error: str):
        """Emit upload error event and store for late-joining clients"""
        error_data = {
            'upload_id': upload_id,
            'error': error,
            'timestamp': datetime.now().isoformat()
        }
        
        # Store error data for late-joining clients
        UploadProgressManager.errored_uploads[upload_id] = error_data
        logger.error(f"Upload error stored: {upload_id} - {error}")
        
        # Emit to room
        await sio.emit('upload-error', error_data, room=f"upload_{upload_id}")
    
    @staticmethod
    async def join_upload_room(sid: str, upload_id: str):
        """Subscribe to upload progress events. If upload already completed, emit immediately."""
        await sio.enter_room(sid, f"upload_{upload_id}")
        if upload_id not in UploadProgressManager.upload_rooms:
            UploadProgressManager.upload_rooms[upload_id] = set()
        UploadProgressManager.upload_rooms[upload_id].add(sid)
        logger.info(f"Client {sid} joined upload room: {upload_id}")
        
        # Race condition fix: Check if upload already completed before client joined
        if upload_id in UploadProgressManager.completed_uploads:
            completion_data = UploadProgressManager.completed_uploads[upload_id]
            logger.info(f"Late join detected - re-emitting upload-complete to {sid} for {upload_id}")
            await sio.emit('upload-complete', completion_data, room=sid)
            # Clean up stored data after re-emitting
            del UploadProgressManager.completed_uploads[upload_id]
        
        # Also check for errors
        elif upload_id in UploadProgressManager.errored_uploads:
            error_data = UploadProgressManager.errored_uploads[upload_id]
            logger.info(f"Late join detected - re-emitting upload-error to {sid} for {upload_id}")
            await sio.emit('upload-error', error_data, room=sid)
            # Clean up stored data after re-emitting
            del UploadProgressManager.errored_uploads[upload_id]
    
    @staticmethod
    async def leave_upload_room(sid: str, upload_id: str):
        """Unsubscribe from upload progress events"""
        await sio.leave_room(sid, f"upload_{upload_id}")
        if upload_id in UploadProgressManager.upload_rooms:
            UploadProgressManager.upload_rooms[upload_id].discard(sid)
            if not UploadProgressManager.upload_rooms[upload_id]:
                del UploadProgressManager.upload_rooms[upload_id]
        logger.info(f"Client {sid} left upload room: {upload_id}")
    
    @staticmethod
    def cleanup_upload_state(upload_id: str):
        """Clean up stored state for an upload (call after client has received events)"""
        if upload_id in UploadProgressManager.completed_uploads:
            del UploadProgressManager.completed_uploads[upload_id]
        if upload_id in UploadProgressManager.errored_uploads:
            del UploadProgressManager.errored_uploads[upload_id]
        if upload_id in UploadProgressManager.upload_rooms:
            del UploadProgressManager.upload_rooms[upload_id]
        logger.debug(f"Cleaned up upload state: {upload_id}")


upload_progress_manager = UploadProgressManager()

# Socket.IO event handlers
@sio.on('connect')
async def connect(sid, environ, auth):
    try:
        await sio.emit('connected', {'status': 'connected'}, room=sid)
        logger.info(f"Successfully sent connected event to {sid}")
    except Exception as e:
        logger.error(f"Failed to send connected event to {sid}: {e}")

@sio.on('connect_error')
async def connect_error(sid, data):
    logger.error(f"Socket.IO connection error for {sid}: {data}")

@sio.on('disconnect')
async def disconnect(sid):
    # Clean up user from all rooms
    session_data = user_sessions.get(sid, {})
    user_name = session_data.get('user_name', "Anonymous")
    project_id = session_data.get('project_id')
    logger.info(f"Client disconnected: {user_name} ({sid})")
    
    if project_id:
        await socket_manager.leave_project_room(sid, project_id)

@sio.on('join-project')
async def join_project(sid, data):
    project_id = data.get('project_id') if isinstance(data, dict) else data
    user_name = data.get('user_name', 'Anonymous') if isinstance(data, dict) else 'Anonymous'
    await socket_manager.join_project_room(sid, project_id, user_name)

@sio.on('leave-project')
async def leave_project(sid, data):
    project_id = data.get('project_id') if isinstance(data, dict) else data
    await socket_manager.leave_project_room(sid, project_id)

@sio.on('add-comment')
async def add_comment(sid, data):
    await socket_manager.add_comment(sid, data)

@sio.on('delete-comment')
async def delete_comment(sid, data):
    comment_id = data.get('comment_id') if isinstance(data, dict) else data
    await socket_manager.delete_comment(sid, comment_id)

@sio.on('get-comments')
async def get_comments(sid, data):
    project_id = data.get('project_id') if isinstance(data, dict) else data
    comments = await socket_manager.get_project_comments(project_id, sid)
    await sio.emit('comments-loaded', {'comments': comments}, room=sid)

@sio.on('ping')
async def handle_ping(sid, data):
    """Handle ping to keep session alive"""
    if await socket_manager.validate_session(sid):
        await sio.emit('pong', {'timestamp': datetime.now().isoformat()}, room=sid)
    else:
        await socket_manager.emit_session_invalid(sid, "Session expired")

# Periodic cleanup task (you'll need to set this up in your main app)
async def periodic_session_cleanup():
    """Run this periodically to clean up expired sessions"""
    await socket_manager.cleanup_expired_sessions()

# Upload progress event handlers
@sio.on('join-upload')
async def join_upload(sid, data):
    """Subscribe to upload progress for a specific upload_id"""
    upload_id = data.get('upload_id') if isinstance(data, dict) else data
    if upload_id:
        await upload_progress_manager.join_upload_room(sid, upload_id)
        await sio.emit('upload-room-joined', {'upload_id': upload_id}, room=sid)

@sio.on('leave-upload')
async def leave_upload(sid, data):
    """Unsubscribe from upload progress"""
    upload_id = data.get('upload_id') if isinstance(data, dict) else data
    if upload_id:
        await upload_progress_manager.leave_upload_room(sid, upload_id)

# Add error handler for any unhandled Socket.IO errors
@sio.on('*')
async def catch_all(event, sid, data):
    logger.info(f"Received event '{event}' from {sid} with data: {data}") 
