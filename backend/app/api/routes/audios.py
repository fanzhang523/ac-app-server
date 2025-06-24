import uuid
from datetime import datetime
from typing import Any, List

from fastapi import APIRouter, HTTPException, Query, Body, UploadFile
from pydantic import HttpUrl
from sqlmodel import func, select
from sqlalchemy import and_

from app.api.deps import CurrentUser, SessionDep
from app.models import Audio, AudioPublic, AudiosPublic, AudioCreate, User, AudioUpdate, Message, Project, ProjectAudioAssociation, ProjectMode    



router = APIRouter()

def user_has_audio_access(session: SessionDep, audio: Audio, user: User, project_id: str = None) -> bool:
    """
    Check if a user has access to an audio either by ownership, team membership, or project access.
    Returns True if:
    1. User is a superuser
    2. User owns the audio
    3. Audio is globally public
    4. Audio is accessible through a public/shared project (if project_id is provided)
    """
    if user.is_superuser or audio.user_id == user.id or audio.is_public:
        return True
    if project_id:
        project = session.get(Project, project_id)
        if project:
            # Check if the audio is associated with this project
            audio_in_project = session.exec(
                select(ProjectAudioAssociation)
                .where(ProjectAudioAssociation.project_id == project_id)
                .where(ProjectAudioAssociation.audio_id == audio.id)
            ).first()
            if audio_in_project:
                # If project is public, anyone can access
                if project.mode == ProjectMode.PUBLIC:
                    return True
                # If project is shared, allow access (you can add more specific logic here)
                elif project.mode == ProjectMode.SHARE:
                    return True
    return False
        


@router.get("/", response_model=List[AudioPublic])
def get_audios(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Retrieve audios.
    """

    if current_user.is_superuser:
        count_statement = select(func.count()).select_from(Audio)
        count = session.exec(count_statement).one()
        statement = select(Audio).offset(skip).order_by(Audio.id.desc()).limit(limit)
        audios = session.exec(statement).all()
    else:
        count_statement = (
            select(func.count())
            .select_from(Audio)
            .where(Audio.user_id == current_user.id)
        )
        count = session.exec(count_statement).one()
        statement = (
            select(Audio)
            .where(Audio.user_id == current_user.id)
            .order_by(Audio.audio_upload_dt.desc())
            .offset(skip)
            .limit(limit)
        )
        audios = session.exec(statement).all()

    return AudiosPublic(data=audios, count=count)


@router.get("/{audio_id}", response_model=AudioPublic)
def read_audio(
    session: SessionDep,
    current_user: CurrentUser,
    audio_id: str,
    project_id: str = None
) -> Any:
    """
    Get audio by ID. Optionally pass project_id to enable project-based access.
    """
    audio = session.get(Audio, audio_id)
    
    if not audio:
        raise HTTPException(status_code=404, detail="Audio not found")
    if not user_has_audio_access(session, audio, current_user, project_id):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    return audio


@router.post("/", response_model=AudioPublic)
def create_audio(
    session: SessionDep,
    current_user: CurrentUser,
    audio_in: AudioCreate
) -> Any:
    audio = Audio(**audio_in.model_dump(), user_id=current_user.id)
    session.add(audio)
    session.commit()
    session.refresh(audio)
    return audio


@router.put("/{audio_id}", response_model=AudioPublic)
def update_audio(
    session: SessionDep,
    current_user: CurrentUser,
    audio_id: str,
    audio_in: AudioUpdate
) -> Any:
    """
    Update an audio.
    """
    audio = session.get(Audio, audio_id)
    if not audio:
        raise HTTPException(status_code=404, detail="Audio not found")
    
    if not user_has_audio_access(session, audio, current_user):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    audio_data = audio_in.model_dump(exclude_unset=True)
    
    for key, value in audio_data.items():
        setattr(audio, key, value)
        
    session.add(audio)
    session.commit()
    session.refresh(audio)
    return audio


@router.delete("/{audio_id}", response_model=Message)
def delete_audio(
    session: SessionDep,
    current_user: CurrentUser,
    audio_id: str
) -> Any:
    """
    Soft delete an audio by removing user association.
    """
    
    audio = session.get(Audio, audio_id)
    if not audio:
        raise HTTPException(status_code=404, detail="Audio not found")
    if not user_has_audio_access(session, audio, current_user):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Remove all project associations
    project_associations = session.exec(
        select(ProjectAudioAssociation)
        .where(ProjectAudioAssociation.audio_id == audio.id)
    ).all() 
    for association in project_associations:
        session.delete(association)
    
    # Remove user association
    audio.user_id = None
    session.add(audio)
    session.commit()
    return Message(message="Audio soft deleted: removed from user and projects")


@router.post("/search", response_model=AudiosPublic)
def search_audios(
    session: SessionDep,
    current_user: CurrentUser,
    search_params: AudioUpdate,
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Search audios based on AudioUpdate fields.  
    """
    if not current_user.is_superuser:
        query = select(Audio).where(Audio.user_id == current_user.id)
    else:
        query = select(Audio)

    # Create a list to store our filter conditions
    filters = []
    
    for field, value in search_params.model_dump(exclude_unset=True).items():
        if value is not None:
            if field in ['title', 'audio_type']:
                filters.append(getattr(Audio, field).ilike(f"%{value}%"))
            else:
                filters.append(getattr(Audio, field) == value)

    # Apply all filters
    if filters:
        query = query.where(and_(*filters))

    # Order by descending audio ID
    query = query.order_by(Audio.audio_upload_dt.desc())

    # Count total results
    count_query = select(func.count()).select_from(query.subquery())
    total_count = session.exec(count_query).one()

    # Apply pagination
    query = query.offset(skip).limit(limit)
    
    audios = session.exec(query).all()
    
    return AudiosPublic(data=audios, count=total_count)