from typing import Any, Dict
from datetime import datetime

from fastapi import APIRouter, HTTPException, Body
from sqlmodel import Session, select
from sqlalchemy import delete, desc, nullslast
from app.api.deps import CurrentUser, SessionDep
from app.models import Project, ProjectCreate, ProjectPublic, ProjectUpdate, Message, Video, ProjectVideoAssociation, ProjectMode
from app.api.routes.videos import user_has_video_access
router = APIRouter()

@router.get("/", response_model=list[ProjectPublic])
def read_projects(session: SessionDep, current_user: CurrentUser, skip: int = 0, limit: int = 100) -> Any:
    """
    Retrieve projects for the current user.
    """
    statment = (
        select(Project)
        .where(Project.user_id == current_user.id)
        .order_by(nullslast(desc(Project.last_opened)))
        .offset(skip)
        .limit(limit)
    )
    projects = session.exec(statment).all()
    
    # Convert each Project to ProjectPublic with video_ids
    project_list = []
    for project in projects:
        video_ids = session.exec(
            select(ProjectVideoAssociation.video_id)
            .where(ProjectVideoAssociation.project_id == project.id)
            .order_by(ProjectVideoAssociation.video_id)
        ).all()
        
        project_dict = project.model_dump()
        project_public = ProjectPublic(**project_dict, video_ids=video_ids)
        project_list.append(project_public)
        
    return project_list


@router.get("/{id}", response_model=ProjectPublic)
def read_project(session: SessionDep, current_user: CurrentUser, id: str) -> Any:
    """
    Get a specific project by ID, including all associated video IDs.
    Users can access their own projects or shared projects.
    """
    project = session.get(Project, id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Check permissions: user owns the project, is superuser, or project is shared
    if not (current_user.is_superuser or 
            project.user_id == current_user.id or 
            project.mode == ProjectMode.SHARE):
        raise HTTPException(status_code=400, detail="Not enough permissions")

    # Only update last_opened if user owns the project
    if project.user_id == current_user.id:
        project.last_opened = datetime.now()
        session.add(project)
        session.commit()
        session.refresh(project)

    # Fetch video IDs associated with the project
    video_ids = session.exec(
        select(ProjectVideoAssociation.video_id)
        .where(ProjectVideoAssociation.project_id == id)
        .order_by(ProjectVideoAssociation.video_id)
    ).all()

    return ProjectPublic(**project.model_dump(), video_ids=video_ids)



@router.post("/", response_model=ProjectPublic)
def create_project(
    *, session: SessionDep, current_user: CurrentUser, project_in: ProjectCreate
) -> Any:
    """
    Create a new project for the current user.
    """
    project = Project.model_validate(project_in)
    project.user_id = current_user.id
    project.last_opened = datetime.now()
    session.add(project)
    session.commit()
    session.refresh(project)
    video_ids = []
    if project_in.video_ids:
        for video_id in project_in.video_ids:
            video = session.get(Video, video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if not user_has_video_access(session, video, current_user):
                raise HTTPException(status_code=400, detail="Not enough permissions")
            association = ProjectVideoAssociation(project_id=project.id, video_id=video_id)
            session.add(association)
            video_ids.append(video_id)
        session.commit()
        session.refresh(project)
    return ProjectPublic(**project.model_dump(), video_ids=video_ids)



@router.put("/{id}", response_model=ProjectPublic)
def update_project(
    *, session: SessionDep, current_user: CurrentUser, id: str, project_in: ProjectUpdate
) -> Any:
    """
    Update a project.
    """
    project = session.get(Project, id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(status_code=400, detail="Not enough permissions")

    project_data = project_in.model_dump(exclude_unset=True)
    for key, value in project_data.items():
        setattr(project, key, value)
    project.last_opened = datetime.now()
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


@router.delete("/{id}", response_model=Message)
def delete_project(session: SessionDep, current_user: CurrentUser, id: str) -> Any:
    """
    Delete a project and all its video associations.
    """
    project = session.get(Project, id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    # Delete all video associations first
    session.exec(
        delete(ProjectVideoAssociation)
        .where(ProjectVideoAssociation.project_id == id)
    )
    
    # Then delete the project
    session.delete(project)
    session.commit()
    return Message(message="Project deleted successfully")


@router.post("/{project_id}/add_videos", response_model=ProjectPublic)
def add_videos_to_project(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: str,
    video_ids: list[int] = Body(...)
) -> Any:
    """
    Add existing videos to a project.
    """
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(status_code=400, detail="Not enough permissions")
    for video_id in video_ids:
        video = session.get(Video, video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        if not user_has_video_access(session, video, current_user):
            raise HTTPException(status_code=400, detail="Not enough permissions")

        association = ProjectVideoAssociation(project_id=project_id, video_id=video_id)
        session.add(association)
    project.last_opened = datetime.now()
    session.commit()
    session.refresh(project)
    
    # Fetch video IDs associated with the project for response
    video_ids = session.exec(
        select(ProjectVideoAssociation.video_id)
        .where(ProjectVideoAssociation.project_id == project_id)
        .order_by(ProjectVideoAssociation.video_id)
    ).all()

    return ProjectPublic(**project.model_dump(), video_ids=video_ids)


@router.post("/{project_id}/remove_videos", response_model=ProjectPublic)
def remove_videos_from_project(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: str,
    video_ids: list[int] = Body(...)
) -> Any:
    """
    Remove a video from a project.
    """
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(status_code=400, detail="Not enough permissions")

    for video_id in video_ids:
        video = session.get(Video, video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        if not user_has_video_access(session, video, current_user):
            raise HTTPException(status_code=400, detail="Not enough permissions")

        association = session.exec(
            select(ProjectVideoAssociation)
            .where(ProjectVideoAssociation.project_id == project_id)
            .where(ProjectVideoAssociation.video_id == video_id)
        ).one_or_none()

        if not association:
            raise HTTPException(status_code=404, detail="Video is not part of this project")

        session.delete(association)
    project.last_opened = datetime.now()
    session.commit()
    session.refresh(project)

    # Fetch video IDs associated with the project for response
    video_ids = session.exec(
        select(ProjectVideoAssociation.video_id)
        .where(ProjectVideoAssociation.project_id == project_id)
        .order_by(ProjectVideoAssociation.video_id)
    ).all()

    return ProjectPublic(**project.model_dump(), video_ids=video_ids)


@router.put("/{project_id}/edits", response_model=Message)
def save_project_edits(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: str,
    edits_data: Dict[str, Any] = Body(...)
) -> Any:
    """
    Save edit data for a project.
    """
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    # Update the edits field
    project.edits = edits_data
    project.last_opened = datetime.now()
    session.add(project)
    session.commit()
    
    return Message(message="Project edits saved successfully")


@router.get("/{project_id}/edits")
def get_project_edits(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    project_id: str
) -> Any:
    """
    Get edit data for a project.
    """
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    # Check permissions: user owns the project, is superuser, or project is shared
    if not (current_user.is_superuser or 
            project.user_id == current_user.id or 
            project.mode == ProjectMode.SHARE):
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    return {"edits": project.edits or {}, "project_id": project_id}
