"""API routes for folder management."""

from typing import Any, Optional
from fastapi import APIRouter, HTTPException, Query
from sqlmodel import func, select

from app.api.deps import CurrentUser, SessionDep
from app.models import (
    Folder,
    FolderCreate,
    FolderUpdate,
    FolderPublic,
    FoldersPublic,
    FolderCategory,
    FolderType,
    Video,
    VideoPublic,
    VideosPublic,
    Message
)
from pydantic import BaseModel
from app.api.utils.folder_utils import (
    ensure_root_folders,
    validate_folder_ownership,
    validate_category_match,
    check_circular_reference
)

router = APIRouter()


class AddVideosToFolderRequest(BaseModel):
    video_ids: list[int]


class AddVideosToFolderResponse(BaseModel):
    added: int
    already_in_folder: int
    total_requested: int
    message: str


@router.get("/", response_model=FoldersPublic)
def list_folders(
    session: SessionDep,
    current_user: CurrentUser,
    category: FolderCategory = Query(..., description="Filter by category (source or clip)"),
    parent_id: Optional[int] = Query(None, description="Parent folder ID, null for root folders"),
    cursor: Optional[int] = Query(None, description="Cursor for pagination (last folder ID)"),
    limit: int = Query(50, le=100, description="Number of items to return")
) -> Any:
    """
    List folders with cursor-based pagination.
    """
    # Ensure root folders exist
    ensure_root_folders(session, current_user.id)
    
    # Build query
    statement = select(Folder).where(
        Folder.user_id == current_user.id,
        Folder.category == category
    )
    
    # Filter by parent
    if parent_id is not None:
        statement = statement.where(Folder.parent_id == parent_id)
    else:
        # Show only root folders when parent_id is None
        statement = statement.where(Folder.parent_id.is_(None))
    
    # Apply cursor pagination
    if cursor:
        statement = statement.where(Folder.id > cursor)
    
    # Order and limit
    statement = statement.order_by(Folder.id).limit(limit + 1)
    folders = session.exec(statement).all()
    
    # Check if there are more results
    has_more = len(folders) > limit
    if has_more:
        folders = folders[:limit]
    
    next_cursor = folders[-1].id if has_more and folders else None
    
    # Build public response with video counts
    public_folders = []
    for folder in folders:
        video_count = session.exec(
            select(func.count()).select_from(Video).where(Video.folder_id == folder.id)
        ).one()
        
        # Get immediate children count
        children_count = session.exec(
            select(func.count()).select_from(Folder).where(Folder.parent_id == folder.id)
        ).one()
        
        public_folder = FolderPublic(
            **folder.model_dump(),
            video_count=video_count,
            children=[]  # Don't load children in list view
        )
        public_folders.append(public_folder)
    
    return FoldersPublic(
        data=public_folders,
        count=len(public_folders)
    )


@router.get("/{folder_id}", response_model=FolderPublic)
def get_folder(
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int
) -> Any:
    """
    Get a specific folder by ID.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Count videos
    video_count = session.exec(
        select(func.count()).select_from(Video).where(Video.folder_id == folder_id)
    ).one()
    
    # Get immediate children (first page only)
    children_statement = select(Folder).where(
        Folder.parent_id == folder_id
    ).order_by(Folder.id).limit(50)
    children = session.exec(children_statement).all()
    
    children_public = [
        FolderPublic(**child.model_dump(), video_count=0, children=[])
        for child in children
    ]
    
    return FolderPublic(
        **folder.model_dump(),
        video_count=video_count,
        children=children_public
    )


@router.get("/{folder_id}/contents")
def get_folder_contents(
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    cursor: Optional[int] = Query(None, description="Cursor for folder pagination"),
    limit: int = Query(50, le=100)
) -> Any:
    """
    Get paginated subfolders only. Use /videos endpoint with folder_id to get videos.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Get subfolders
    folders_statement = select(Folder).where(Folder.parent_id == folder_id)
    if cursor:
        folders_statement = folders_statement.where(Folder.id > cursor)
    folders_statement = folders_statement.order_by(Folder.id).limit(limit + 1)
    subfolders = session.exec(folders_statement).all()
    
    has_more_folders = len(subfolders) > limit
    if has_more_folders:
        subfolders = subfolders[:limit]
    next_cursor = subfolders[-1].id if has_more_folders and subfolders else None
    
    # Build public responses with video counts for each subfolder
    public_folders = []
    for f in subfolders:
        video_count = session.exec(
            select(func.count()).select_from(Video).where(Video.folder_id == f.id)
        ).one()
        public_folders.append(
            FolderPublic(**f.model_dump(), video_count=video_count, children=[])
        )
    
    # Get video count for current folder
    folder_video_count = session.exec(
        select(func.count()).select_from(Video).where(Video.folder_id == folder_id)
    ).one()
    
    return {
        "folder": FolderPublic(**folder.model_dump(), video_count=folder_video_count, children=[]),
        "subfolders": public_folders,
        "next_cursor": next_cursor
    }


@router.post("/", response_model=FolderPublic)
def create_folder(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    folder_in: FolderCreate
) -> Any:
    """
    Create a new folder.
    """
    # Ensure root folders exist
    source_root, clip_root = ensure_root_folders(session, current_user.id)
    
    # Validate parent if specified
    if folder_in.parent_id:
        parent = validate_folder_ownership(session, folder_in.parent_id, current_user.id)
        # Validate category match
        validate_category_match(parent, folder_in.category)
    else:
        # Creating at root level - ensure we're not creating another root folder
        if folder_in.type == FolderType.ROOT:
            raise HTTPException(
                status_code=400,
                detail="Cannot create root folders manually. They are created automatically."
            )
    
    # Create folder
    folder = Folder.model_validate(
        folder_in,
        update={"user_id": current_user.id}
    )
    
    session.add(folder)
    session.commit()
    session.refresh(folder)
    
    # Add videos to folder if video_ids provided
    video_count = 0
    if folder_in.video_ids:
        from app.models import VideoType
        
        for video_id in folder_in.video_ids:
            # Get video
            video = session.get(Video, video_id)
            if not video:
                raise HTTPException(
                    status_code=404,
                    detail=f"Video with id {video_id} not found"
                )
            
            # Check ownership
            if video.user_id != current_user.id:
                raise HTTPException(
                    status_code=403,
                    detail=f"Not enough permissions for video {video_id}"
                )
            
            # Validate category match
            video_category = FolderCategory.SOURCE if video.video_type == VideoType.SOURCE else FolderCategory.CLIP
            validate_category_match(folder, video_category)
            
            # Move video to folder
            video.folder_id = folder.id
            session.add(video)
        
        session.commit()
        session.refresh(folder)
        video_count = len(folder_in.video_ids)
    
    return FolderPublic(
        **folder.model_dump(),
        video_count=video_count,
        children=[]
    )


@router.put("/{folder_id}", response_model=FolderPublic)
def update_folder(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    folder_in: FolderUpdate
) -> Any:
    """
    Update a folder.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Cannot modify root folders
    if folder.type == FolderType.ROOT:
        raise HTTPException(
            status_code=400,
            detail="Cannot modify root folders"
        )
    
    # Validate new parent if being changed
    if folder_in.parent_id is not None:
        # Check circular reference
        check_circular_reference(session, folder_id, folder_in.parent_id)
        
        # Validate parent exists and belongs to user
        parent = validate_folder_ownership(session, folder_in.parent_id, current_user.id)
        
        # Validate category match
        validate_category_match(parent, folder.category)
    
    # Update fields
    update_data = folder_in.model_dump(exclude_unset=True)
    folder.sqlmodel_update(update_data)
    
    session.add(folder)
    session.commit()
    session.refresh(folder)
    
    # Get video count and children for response
    video_count = session.exec(
        select(func.count()).select_from(Video).where(Video.folder_id == folder_id)
    ).one()
    
    children_statement = select(Folder).where(Folder.parent_id == folder_id).limit(50)
    children = session.exec(children_statement).all()
    children_public = [
        FolderPublic(**child.model_dump(), video_count=0, children=[])
        for child in children
    ]
    
    return FolderPublic(
        **folder.model_dump(),
        video_count=video_count,
        children=children_public
    )


@router.delete("/{folder_id}", response_model=Message)
def delete_folder(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    delete_videos: bool = Query(False, description="Whether to delete videos inside the folder")
) -> Any:
    """
    Delete a folder.
    By default, child folders and videos are moved to parent (or left unassigned if no parent).
    If delete_videos=true, all videos in the folder are permanently deleted.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Cannot delete root folders
    if folder.type == FolderType.ROOT:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete root folders"
        )
    
    # Move child folders to parent
    children_statement = select(Folder).where(Folder.parent_id == folder_id)
    children = session.exec(children_statement).all()
    for child in children:
        child.parent_id = folder.parent_id
        session.add(child)
    
    # Handle videos based on delete_videos flag
    videos_statement = select(Video).where(Video.folder_id == folder_id)
    videos = session.exec(videos_statement).all()
    
    if delete_videos:
        # Delete all videos in the folder permanently
        for video in videos:
            session.delete(video)
    else:
        # Move videos to parent (or leave unassigned if no parent)
        for video in videos:
            video.folder_id = folder.parent_id
            session.add(video)
    
    # Delete the folder
    session.delete(folder)
    session.commit()
    
    return Message(message="Folder deleted successfully")


@router.get("/{folder_id}/videos", response_model=VideosPublic)
def list_folder_videos(
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    cursor: Optional[int] = Query(None, description="Cursor for pagination (last video ID)"),
    limit: int = Query(50, le=100)
) -> Any:
    """
    List videos in a folder with cursor-based pagination.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Build query with composite index optimization
    statement = select(Video).where(Video.folder_id == folder_id)
    if cursor:
        statement = statement.where(Video.id > cursor)
    statement = statement.order_by(Video.id).limit(limit + 1)
    
    videos = session.exec(statement).all()
    
    has_more = len(videos) > limit
    if has_more:
        videos = videos[:limit]
    
    # Build public response with tags
    public_videos = []
    for video in videos:
        from app.models import Tag, VideoTagAssociation
        tags_statement = (
            select(Tag)
            .join(VideoTagAssociation)
            .where(VideoTagAssociation.video_id == video.id)
        )
        tags = session.exec(tags_statement).all()
        tag_names = [tag.name for tag in tags]
        
        public_videos.append(VideoPublic(**video.model_dump(), tag_names=tag_names))
    
    return VideosPublic(
        data=public_videos,
        count=len(public_videos)
    )


@router.post("/{folder_id}/videos/{video_id}", response_model=Message)
def move_video_to_folder(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    video_id: int
) -> Any:
    """
    Move a video into a folder.
    Validates that video type matches folder category.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    # Get video
    video = session.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    
    # Check ownership
    if video.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Validate category match
    from app.models import VideoType
    video_category = FolderCategory.SOURCE if video.video_type == VideoType.SOURCE else FolderCategory.CLIP
    validate_category_match(folder, video_category)
    
    # Move video
    video.folder_id = folder_id
    session.add(video)
    session.commit()
    
    return Message(message="Video moved to folder successfully")


@router.post("/{folder_id}/videos", response_model=AddVideosToFolderResponse)
def add_videos_to_folder(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    folder_id: int,
    request: AddVideosToFolderRequest
) -> Any:
    """
    Add multiple videos to a folder.
    Validates that video types match folder category.
    Skips videos already in the folder and returns detailed counts.
    """
    folder = validate_folder_ownership(session, folder_id, current_user.id)
    
    if not request.video_ids:
        raise HTTPException(status_code=400, detail="No video IDs provided")
    
    from app.models import VideoType
    
    added = 0
    already_in_folder = 0
    total_requested = len(request.video_ids)
    
    for video_id in request.video_ids:
        # Get video
        video = session.get(Video, video_id)
        if not video:
            raise HTTPException(
                status_code=404,
                detail=f"Video with id {video_id} not found"
            )
        
        # Check ownership
        if video.user_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail=f"Not enough permissions for video {video_id}"
            )
        
        # Validate category match
        video_category = FolderCategory.SOURCE if video.video_type == VideoType.SOURCE else FolderCategory.CLIP
        validate_category_match(folder, video_category)
        
        # Check if video is already in this folder
        if video.folder_id == folder_id:
            already_in_folder += 1
            continue
        
        # Move video to folder
        video.folder_id = folder_id
        session.add(video)
        added += 1
    
    session.commit()
    
    # Build appropriate message
    if already_in_folder == total_requested:
        message = f"All {total_requested} video(s) are already in this folder"
    elif already_in_folder > 0:
        message = f"{added} video(s) added to folder ({already_in_folder} already in folder)"
    else:
        message = f"{added} video(s) added to folder successfully"
    
    return AddVideosToFolderResponse(
        added=added,
        already_in_folder=already_in_folder,
        total_requested=total_requested,
        message=message
    )

