from typing import Any
from fastapi import APIRouter, HTTPException
from sqlmodel import Session, select
from app.core.db import engine
from app.models import Comment, CommentCreate, CommentUpdate, CommentPublic, CommentsPublic

router = APIRouter()


@router.get("/{project_id}", response_model=CommentsPublic)
def get_project_comments(project_id: str) -> Any:
    """Get all comments for a project"""
    with Session(engine) as session:
        comments = session.exec(
            select(Comment)
            .where(Comment.project_id == project_id)
            .order_by(Comment.created_at)
        ).all()
        
        return CommentsPublic(
            data=[CommentPublic.model_validate(comment) for comment in comments],
            count=len(comments)
        )


@router.post("/{project_id}", response_model=CommentPublic)
def create_comment(project_id: str, comment_in: CommentCreate) -> Any:
    """Create a new comment (REST fallback - prefer Socket.IO)"""
    with Session(engine) as session:
        # Ensure project_id matches
        comment_in.project_id = project_id
        
        comment = Comment.model_validate(comment_in)
        session.add(comment)
        session.commit()
        session.refresh(comment)
        
        return CommentPublic.model_validate(comment)


@router.put("/{comment_id}", response_model=CommentPublic)  
def update_comment(comment_id: str, comment_in: CommentUpdate) -> Any:
    """Update a comment"""
    with Session(engine) as session:
        comment = session.exec(select(Comment).where(Comment.id == comment_id)).first()
        if not comment:
            raise HTTPException(status_code=404, detail="Comment not found")
        
        comment_data = comment_in.model_dump(exclude_unset=True)
        comment.sqlmodel_update(comment_data)
        session.add(comment)
        session.commit()
        session.refresh(comment)
        
        return CommentPublic.model_validate(comment)


@router.delete("/{comment_id}")
def delete_comment(comment_id: str) -> Any:
    """Delete a comment (REST fallback - prefer Socket.IO)"""
    with Session(engine) as session:
        comment = session.exec(select(Comment).where(Comment.id == comment_id)).first()
        if not comment:
            raise HTTPException(status_code=404, detail="Comment not found")
        
        session.delete(comment)
        session.commit()
        
        return {"message": "Comment deleted successfully"} 