import uuid
from datetime import datetime
from typing import Any
from fastapi import APIRouter, HTTPException, UploadFile, Body, Form
from fastapi.responses import RedirectResponse
from sqlmodel import func, select, or_
from sqlalchemy import desc, nullslast

from app.api.deps import CurrentUser, SessionDep
from app.models import (
    PublishedExport, 
    PublishedExportCreate, 
    PublishedExportPublic, 
    PublishedExportsPublic, 
    PublishedExportUpdate,
    Project,
    Message
)
from app.tools.azure import upload_file_to_blob_storage, generate_blob_sas_url


router = APIRouter()


@router.post('/generate_link', response_model=PublishedExportPublic)
def generate_link(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    video_file: UploadFile,
    thumbnail_file: UploadFile,
    project_id: str = Form(...),
    tags: str = Form(None),
    description: str = Form(None)
):
    """
    Generate a shareable link for a project by uploading video files to Azure Blob Storage
    and creating a published export entry with optional tags and description.
    """
    # Verify project exists and user has access
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    if project.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not enough permissions to share this project")
    
    date = datetime.now().strftime("%m%d%y")
    request_uid = f"{date}-{uuid.uuid4()}"
    container_name = "share"
    
    try:
        # Upload the file and get the URL
        upload_file_to_blob_storage(video_file, request_uid, container_name=container_name, playable=True, thumbnail_file=thumbnail_file)
        
        # Create PublishedExport record
        published_export_data = PublishedExportCreate(
            id=request_uid,
            project_id=project_id,
            video_filename=video_file.filename,
            tags=tags,
            description=description,
            created_at=datetime.now()
        )
        
        published_export = PublishedExport.model_validate(published_export_data.model_dump())
        published_export.user_id = current_user.id
        
        session.add(published_export)
        session.commit()
        session.refresh(published_export)
        
        return PublishedExportPublic(**published_export.model_dump())
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.api_route("/{published_export_id}/fetch", methods=["GET", "HEAD"])
def fetch_published_file(
    session: SessionDep,
    current_user: CurrentUser,
    published_export_id: str,
    type: str
):
    """
    Generate a time-limited SAS URL for a published export asset in the share container.
    """
    published_export = session.get(PublishedExport, published_export_id)
    if not published_export:
        raise HTTPException(status_code=404, detail="Published export not found")

    video_filename = published_export.video_filename or ""
    video_stem = video_filename.split(".")[0] if video_filename else published_export_id

    file_paths = {
        "video": f"{published_export_id}/{video_stem}.mp4",
        "thumbnail": f"{published_export_id}/thumbnail.jpg",
        "html": f"{published_export_id}/index.html",
    }

    if type not in file_paths:
        error_message = { "status": "error", "data": {"message": "Invalid file type requested"}}
        raise HTTPException(status_code=400, detail=error_message)

    try:
        sas_url = generate_blob_sas_url(
            file_paths[type],
            container_name="share",
            expiry_minutes=15,
            as_attachment=False,
        )
        response = RedirectResponse(url=sas_url, status_code=302)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/", response_model=PublishedExportsPublic)
def read_published_exports(
    session: SessionDep, 
    current_user: CurrentUser, 
    skip: int = 0, 
    limit: int = 100
) -> Any:
    """
    Retrieve all published exports.
    """
    count_statement = select(func.count()).select_from(PublishedExport)
    count = session.exec(count_statement).one()
    
    statement = select(PublishedExport).order_by(
        nullslast(desc(PublishedExport.created_at)),
        PublishedExport.id
    ).offset(skip).limit(limit)
    published_exports = session.exec(statement).all()

    public_exports = [PublishedExportPublic(**export.model_dump()) for export in published_exports]
    return PublishedExportsPublic(data=public_exports, count=count)


@router.get("/{published_export_id}", response_model=PublishedExportPublic)
def read_published_export(
    session: SessionDep, 
    current_user: CurrentUser,  
    published_export_id: str
) -> Any:
    """
    Get a specific published export by ID.
    """
    published_export = session.get(PublishedExport, published_export_id)
    
    if not published_export:
        raise HTTPException(status_code=404, detail="Published export not found")
    
    # Check permissions
    if not current_user.is_superuser and published_export.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    return PublishedExportPublic(**published_export.model_dump())


@router.get("/by-project/{project_id}", response_model=PublishedExportsPublic)
def read_published_exports_by_project_id(
    session: SessionDep, 
    current_user: CurrentUser, 
    project_id: str
) -> Any:
    """
    Get all published export entries for a specific project ID.
    """
    # Check if user has access to this project
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    if not current_user.is_superuser and project.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    statement = select(PublishedExport).where(PublishedExport.project_id == project_id).order_by(
        nullslast(desc(PublishedExport.created_at)),
        PublishedExport.id
    )
    published_exports = session.exec(statement).all()
    public_exports = [PublishedExportPublic(**export.model_dump()) for export in published_exports]
    return PublishedExportsPublic(data=public_exports, count=len(public_exports))


@router.put("/{published_export_id}", response_model=PublishedExportPublic)
def update_published_export(
    session: SessionDep,
    current_user: CurrentUser,
    published_export_id: str,
    export_update: PublishedExportUpdate
) -> Any:
    """
    Update a published export (mainly for updating video filename).
    """
    published_export = session.get(PublishedExport, published_export_id)
    
    if not published_export:
        raise HTTPException(status_code=404, detail="Published export not found")
    
    # Check permissions
    if not current_user.is_superuser and published_export.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    # Update fields
    update_data = export_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(published_export, field, value)
    
    session.add(published_export)
    session.commit()
    session.refresh(published_export)
    
    return PublishedExportPublic(**published_export.model_dump())


@router.delete("/{published_export_id}", response_model=Message)
def delete_published_export(
    session: SessionDep, 
    current_user: CurrentUser, 
    published_export_id: str
) -> Any:
    """
    Delete a published export entry.
    """
    published_export = session.get(PublishedExport, published_export_id)
    
    if not published_export:
        raise HTTPException(status_code=404, detail="Published export not found")
    
    # Check permissions
    if not current_user.is_superuser and published_export.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    session.delete(published_export)
    session.commit()
    
    return Message(message="Published export deleted successfully")


@router.post("/search", response_model=PublishedExportsPublic)
def search_published_exports(
    session: SessionDep,
    current_user: CurrentUser,
    search_term: str = Body(..., embed=True),
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Search published exports by video filename, project_id, tags, or description.
    """
    if current_user.is_superuser:
        query = select(PublishedExport)
    else:
        query = select(PublishedExport).where(PublishedExport.user_id == current_user.id)

    # Add search filters
    search_filter = or_(
        PublishedExport.video_filename.ilike(f"%{search_term}%"),
        PublishedExport.project_id.ilike(f"%{search_term}%"),
        PublishedExport.tags.ilike(f"%{search_term}%"),
        PublishedExport.description.ilike(f"%{search_term}%")
    )
    query = query.where(search_filter)

    # Order by creation date desc (nulls last), then by id
    query = query.order_by(
        nullslast(desc(PublishedExport.created_at)),
        PublishedExport.id
    )

    # Count total results
    count_query = select(func.count()).select_from(query.subquery())
    total_count = session.exec(count_query).one()

    # Apply pagination
    query = query.offset(skip).limit(limit)
    published_exports = session.exec(query).all()

    public_exports = [PublishedExportPublic(**export.model_dump()) for export in published_exports]
    return PublishedExportsPublic(data=public_exports, count=total_count) 
