import socketio
from typing import Dict, Set
from loguru import logger
from sqlmodel import Session, select
from app.core.db import engine
from app.models import Comment, CommentCreate, Project
from datetime import datetime
from app.core.config import settings

# Create Socket.IO server with proper CORS configuration
cors_origins = []
if settings.BACKEND_CORS_ORIGINS:
    cors_origins = [str(origin).strip("/") for origin in settings.BACKEND_CORS_ORIGINS]

sio = socketio.AsyncServer(
    cors_allowed_origins=cors_origins or ["*"],
    async_mode='asgi',
    logger=True,
    engineio_logger=True
)

# In-memory storage for active connections
project_rooms: Dict[str, Set[str]] = {}  # project_id -> set of session_ids
user_sessions: Dict[str, str] = {}  # session_id -> user_name


class CommentSocketManager:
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
            
            # Track in memory
            if project_id not in project_rooms:
                project_rooms[project_id] = set()
            project_rooms[project_id].add(sid)
            user_sessions[sid] = user_name
            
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
            user_name = user_sessions.get(sid, "Anonymous")
            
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
                
                # Broadcast to project room
                comment_response = {
                    'id': comment.id,
                    'text': comment.text,
                    'timestamp': comment.timestamp,
                    'authorName': comment.author_name,
                    'authorAvatar': comment.author_avatar,
                    'projectId': comment.project_id,
                    'createdAt': comment.created_at.isoformat(),
                    'isPinned': comment.timestamp is not None  # Derived from timestamp
                }
                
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
    async def get_project_comments(project_id: str):
        """Get all comments for a project"""
        try:
            with Session(engine) as session:
                comments = session.exec(
                    select(Comment)
                    .where(Comment.project_id == project_id)
                    .order_by(Comment.created_at)
                ).all()
                
                return [
                    {
                        'id': comment.id,
                        'text': comment.text,
                        'timestamp': comment.timestamp,
                        'authorName': comment.author_name,
                        'authorAvatar': comment.author_avatar,
                        'projectId': comment.project_id,
                        'createdAt': comment.created_at.isoformat(),
                        'isPinned': comment.timestamp is not None  # Derived from timestamp
                    }
                    for comment in comments
                ]
        except Exception as e:
            logger.error(f"Error fetching comments: {e}")
            return []


# Initialize manager
socket_manager = CommentSocketManager()

# Socket.IO event handlers
@sio.on('connect')
async def connect(sid, environ, auth):
    logger.info(f"Client connected: {sid}")
    await sio.emit('connected', {'status': 'connected'}, room=sid)

@sio.on('disconnect')
async def disconnect(sid):
    logger.info(f"Client disconnected: {sid}")
    # Clean up user from all rooms
    user_name = user_sessions.get(sid, "Anonymous")
    rooms_to_leave = []
    
    for project_id, sessions in project_rooms.items():
        if sid in sessions:
            rooms_to_leave.append(project_id)
    
    for project_id in rooms_to_leave:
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
    comments = await socket_manager.get_project_comments(project_id)
    await sio.emit('comments-loaded', {'comments': comments}, room=sid) 