import uuid
from datetime import datetime
from typing import Any, List, Literal

from fastapi import APIRouter, HTTPException, Query, Body, UploadFile
from pydantic import HttpUrl
from sqlmodel import func, select
from sqlalchemy import and_, asc, desc

from app.api.deps import CurrentUser, SessionDep
from app.models import Video, VideoCreate, VideoPublic, VideosPublic, VideoUpdate, Message, Tag, VideoTagAssociation, Project, ProjectVideoAssociation, User, TeamMembership, ProjectMode, VideoType, PipelineType
from app.tools.azure import upload_file_to_blob_storage


router = APIRouter()



@router.get("/", response_model=VideosPublic)
def read_videos(
    session: SessionDep, 
    current_user: CurrentUser, 
    cursor: int | None = Query(None, description="Cursor for pagination (last video ID)"),
    limit: int = Query(50, le=100),
    folder_id: int | None = Query(None, description="Filter by folder ID, use 'null' for unassigned videos"),
    video_type: VideoType | None = Query(None, description="Filter by video type (source or clip)"),
    pipeline_type: PipelineType = Query(PipelineType.STANDARD, description="Filter by pipeline type (standard or auto_clip)"),
    sort_by: Literal['id', 'created_at', 'title'] | None = Query(None, description="Sort by field: 'id', 'created_at', or 'title'"),
    sort_order: Literal['asc', 'desc'] | None = Query(None, description="Sort order: 'asc' or 'desc'"),
    search_text: str | None = Query(None, description="Search query text"),
    search_field: Literal['title', 'description', 'tags'] | None = Query(None, description="Field to search: 'title', 'description', or 'tags'")
) -> Any:
    """
    Retrieve videos with cursor-based pagination.
    Optionally filter by folder_id. Use folder_id=null to get unassigned videos.
    Optionally filter by video_type to get only SOURCE or CLIP videos.
    Optionally sort by 'id', 'created_at', or 'title' in 'asc' or 'desc' order.
    Optionally search by 'title', 'description', or 'tags' using search_text.
    """
    
    # Map sort_by parameter to actual Video model columns
    sort_column_map = {
        'id': Video.id,
        'created_at': Video.video_upload_dt,
        'title': Video.title
    }
    
    # Default sorting: id desc (for backward compatibility)
    effective_sort_by = sort_by or 'id'
    effective_sort_order = sort_order or 'desc'
    
    sort_column = sort_column_map.get(effective_sort_by, Video.id)
    order_func = desc if effective_sort_order == 'desc' else asc
    
    # Build search subquery for tags if searching by tags
    tag_video_ids = None
    if search_text and search_field == 'tags':
        tag_subquery = (
            select(VideoTagAssociation.video_id)
            .join(Tag, VideoTagAssociation.tag_id == Tag.id)
            .where(Tag.name.ilike(f"%{search_text}%"))
        )
        tag_video_ids = tag_subquery

    if current_user.is_superuser:
        count_statement = select(func.count()).select_from(Video)
        statement = select(Video)
        
        # Apply folder filter
        if folder_id == 0:  # Special case: 0 means null/unassigned
            count_statement = count_statement.where(Video.folder_id.is_(None))
            statement = statement.where(Video.folder_id.is_(None))
        elif folder_id is not None:
            count_statement = count_statement.where(Video.folder_id == folder_id)
            statement = statement.where(Video.folder_id == folder_id)
        
        # Apply video type filter
        if video_type is not None:
            count_statement = count_statement.where(Video.video_type == video_type)
            statement = statement.where(Video.video_type == video_type)
        
        # Apply pipeline type filter
        count_statement = count_statement.where(Video.pipeline_type == pipeline_type)
        statement = statement.where(Video.pipeline_type == pipeline_type)
        
        # Apply search filter
        if search_text and search_field:
            if search_field == 'title':
                count_statement = count_statement.where(Video.title.ilike(f"%{search_text}%"))
                statement = statement.where(Video.title.ilike(f"%{search_text}%"))
            elif search_field == 'description':
                count_statement = count_statement.where(Video.description.ilike(f"%{search_text}%"))
                statement = statement.where(Video.description.ilike(f"%{search_text}%"))
            elif search_field == 'tags' and tag_video_ids is not None:
                count_statement = count_statement.where(Video.id.in_(tag_video_ids))
                statement = statement.where(Video.id.in_(tag_video_ids))
        
        # Apply cursor pagination
        if cursor:
            statement = statement.where(Video.id < cursor)
            
        count = session.exec(count_statement).one()
        statement = statement.order_by(order_func(sort_column)).limit(limit)
        videos = session.exec(statement).all()
    else:
        count_statement = (
            select(func.count())
            .select_from(Video)
            .where(Video.user_id == current_user.id)
        )
        statement = (
            select(Video)
            .where(Video.user_id == current_user.id)
        )
        
        # Apply folder filter
        if folder_id == 0:  # Special case: 0 means null/unassigned
            count_statement = count_statement.where(Video.folder_id.is_(None))
            statement = statement.where(Video.folder_id.is_(None))
        elif folder_id is not None:
            count_statement = count_statement.where(Video.folder_id == folder_id)
            statement = statement.where(Video.folder_id == folder_id)
        
        # Apply video type filter
        if video_type is not None:
            count_statement = count_statement.where(Video.video_type == video_type)
            statement = statement.where(Video.video_type == video_type)
        
        # Apply pipeline type filter
        count_statement = count_statement.where(Video.pipeline_type == pipeline_type)
        statement = statement.where(Video.pipeline_type == pipeline_type)
        
        # Apply search filter
        if search_text and search_field:
            if search_field == 'title':
                count_statement = count_statement.where(Video.title.ilike(f"%{search_text}%"))
                statement = statement.where(Video.title.ilike(f"%{search_text}%"))
            elif search_field == 'description':
                count_statement = count_statement.where(Video.description.ilike(f"%{search_text}%"))
                statement = statement.where(Video.description.ilike(f"%{search_text}%"))
            elif search_field == 'tags' and tag_video_ids is not None:
                count_statement = count_statement.where(Video.id.in_(tag_video_ids))
                statement = statement.where(Video.id.in_(tag_video_ids))
        
        # Apply cursor pagination
        if cursor:
            statement = statement.where(Video.id < cursor)
            
        count = session.exec(count_statement).one()
        statement = statement.order_by(order_func(sort_column)).limit(limit)
        videos = session.exec(statement).all()
        # Fetch tags for each video
    public_videos = []
    for video in videos:
        tags_statement = (
            select(Tag)
            .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
            .where(VideoTagAssociation.video_id == video.id)
        )
        tags = session.exec(tags_statement).all()
        tag_names = [tag.name for tag in tags]
        public_video = VideoPublic(**video.dict(), tag_names=tag_names)
        public_videos.append(public_video)

    return VideosPublic(data=public_videos, count=count)


# get n most recent videos
@router.get("/recent", response_model=VideosPublic)
def read_recent_videos(
    session: SessionDep, current_user: CurrentUser, limit: int = 3
) -> Any:
    """
    Retrieve the most recent videos.
    """
    statement = (
        select(Video)
        .where(Video.user_id == current_user.id)
        .where(Video.video_upload_dt.is_not(None))
        .order_by(Video.video_upload_dt.desc())
        .limit(limit)
    )
    videos = session.exec(statement).all()
    public_videos = []
    for video in videos:
        tags_statement = (
            select(Tag)
            .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
            .where(VideoTagAssociation.video_id == video.id)
        )
        tags = session.exec(tags_statement).all()
        tag_names = [tag.name for tag in tags]
        public_video = VideoPublic(**video.model_dump(), tag_names=tag_names)
        public_videos.append(public_video)
        
    return VideosPublic(data=public_videos, count=len(public_videos))


def user_has_video_access(session: SessionDep, video: Video, user: User, project_id: str = None) -> bool:
    """
    Check if a user has access to a video either by ownership, team membership, or project access.
    Returns True if:
    1. User is a superuser
    2. User owns the video
    3. Video is globally public
    4. User is in the same team as the video owner
    5. Video is accessible through a public/shared project (if project_id is provided)
    """
    if user.is_superuser or video.user_id == user.id or video.is_public:
        return True

    # Check project-based access if project_id is provided
    if project_id:
        project = session.get(Project, project_id)
        if project:
            # Check if the video is associated with this project
            video_in_project = session.exec(
                select(ProjectVideoAssociation)
                .where(ProjectVideoAssociation.project_id == project_id)
                .where(ProjectVideoAssociation.video_id == video.id)
            ).first()
            
            if video_in_project:
                # If project is public, anyone can access
                if project.mode == ProjectMode.PUBLIC:
                    return True
                # If project is shared, allow access (you can add more specific logic here)
                elif project.mode == ProjectMode.SHARE:
                    return True

    # Check team membership (only if video has a user_id)
    if video.user_id:
        # Get all teams that both the video owner and current user belong to
        common_teams = session.exec(
            select(TeamMembership.team_id)
            .where(TeamMembership.user_id == user.id)
            .where(TeamMembership.team_id.in_(
                select(TeamMembership.team_id)
                .where(TeamMembership.user_id == video.user_id)
            ))
        ).all()
        
        return len(common_teams) > 0
    
    return False


@router.get("/by-game-id/{game_id}", response_model=VideoPublic)
def read_video_by_game_id(session: SessionDep, current_user: CurrentUser, game_id: str) -> Any:
    """
    Get video by game_id (the UUID-based identifier used in blob storage).
    """
    video = session.exec(select(Video).where(Video.game_id == game_id)).first()

    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    if not (video.is_public or user_has_video_access(session, video, current_user)):
        raise HTTPException(status_code=403, detail="Not enough permissions")

    tags_statement = (
        select(Tag)
        .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
        .where(VideoTagAssociation.video_id == video.id)
    )
    tags = session.exec(tags_statement).all()
    tag_names = [tag.name for tag in tags]
    return VideoPublic(**video.model_dump(), tag_names=tag_names)


@router.get("/{id}", response_model=VideoPublic)
def read_video(session: SessionDep, current_user: CurrentUser, id: int, project_id: str = None) -> Any:
    """
    Get video by ID. Optionally pass project_id to enable project-based access.
    """
    video = session.get(Video, id)
    
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    
    if not (video.is_public or user_has_video_access(session, video, current_user, project_id)):
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    tags_statement = (
        select(Tag)
        .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
        .where(VideoTagAssociation.video_id == video.id)
    )
    tags = session.exec(tags_statement).all()
    tag_names = [tag.name for tag in tags]
    public_video = VideoPublic(**video.model_dump(), tag_names=tag_names)
    return public_video



@router.post("/", response_model=VideoPublic)
def create_video(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    video_in: VideoCreate
) -> Any:
    """
    Create new video and associate it with a project if project_id is provided.
    Optionally assign to a folder if folder_id is provided.
    """
    # Validate folder if provided
    if hasattr(video_in, 'folder_id') and video_in.folder_id:
        from app.models import Folder, VideoType, FolderCategory
        from app.api.utils.folder_utils import validate_folder_ownership, validate_category_match
        
        folder = validate_folder_ownership(session, video_in.folder_id, current_user.id)
        
        # Validate category match
        video_category = FolderCategory.SOURCE if video_in.video_type == VideoType.SOURCE else FolderCategory.CLIP
        validate_category_match(folder, video_category)
    
    # Extract tags before validation to avoid SQLAlchemy relationship issues
    tags_list = video_in.tags
    
    # Create a dict from video_in excluding tags
    video_data = video_in.model_dump(exclude={"tags"})
    
    # Create the video object
    video = Video.model_validate(video_data)
    video.user_id = current_user.id  # Set the current user as the owner of the video
    session.add(video)
    session.commit()
    session.refresh(video)

    # Handle tags if provided
    tag_names = []
    if tags_list:
        for tag_name in tags_list:
            tag = session.exec(select(Tag).where(Tag.name == tag_name)).one_or_none()
            if not tag:
                tag = Tag(name=tag_name)
                session.add(tag)
                session.commit()
                session.refresh(tag)
            
            association = VideoTagAssociation(video_id=video.id, tag_id=tag.id)
            session.add(association)
            tag_names.append(tag_name)
        session.commit()

     # Prepare public video data
    video_data_for_public = video.model_dump(mode="python")
    video_data_for_public["id"] = video.id
    video_data_for_public["user_id"] = video.user_id

    public_video = VideoPublic(**video_data_for_public, tag_names=tag_names)
    
    # Associate video with a project if project_id is provided
    if video_in.project_id:
        project = session.get(Project, video_in.project_id)
        if not project or project.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Project not found or not owned by user")

        association = ProjectVideoAssociation(project_id=video_in.project_id, video_id=video.id)
        session.add(association)
        session.commit()

    return public_video


@router.put("/{id}", response_model=VideoPublic)
def update_video(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    video_in: VideoUpdate,
) -> Any:
    """
    Update a video.
    """
    video = session.get(Video, id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    
    # only owner can update it
    if video.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    video_data = video_in.model_dump(exclude_unset=True)
    
    # Validate folder if being updated
    if 'folder_id' in video_data and video_data['folder_id'] is not None:
        from app.models import Folder, VideoType, FolderCategory
        from app.api.utils.folder_utils import validate_folder_ownership, validate_category_match
        
        folder = validate_folder_ownership(session, video_data['folder_id'], current_user.id)
        
        # Validate category match
        video_category = FolderCategory.SOURCE if video.video_type == VideoType.SOURCE else FolderCategory.CLIP
        validate_category_match(folder, video_category)
    
    # Handle tag updates separately
    new_tags = video_data.pop('tags', None)
    
    for key, value in video_data.items():
        setattr(video, key, value)
    
    if new_tags is not None:
        # Get current tags
        current_tags = session.exec(
            select(Tag)
            .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
            .where(VideoTagAssociation.video_id == video.id)
        ).all()
        current_tag_names = {tag.name for tag in current_tags}
        
        # Determine tags to add and remove
        tags_to_add = set(new_tags) - current_tag_names
        tags_to_remove = current_tag_names - set(new_tags)
        
        # Remove tags
        for tag_name in tags_to_remove:
            tag = next(tag for tag in current_tags if tag.name == tag_name)
            association = session.exec(
                select(VideoTagAssociation)
                .where(VideoTagAssociation.video_id == video.id)
                .where(VideoTagAssociation.tag_id == tag.id)
            ).one()
            session.delete(association)
        
        # Add new tags
        for tag_name in tags_to_add:
            tag = session.exec(select(Tag).where(Tag.name == tag_name)).one_or_none()
            if not tag:
                tag = Tag(name=tag_name)
                session.add(tag)
                session.flush()  # This will assign an ID to the new tag
            
            association = VideoTagAssociation(video_id=video.id, tag_id=tag.id)
            session.add(association)
    
    session.add(video)
    session.commit()
    session.refresh(video)
    
    # Fetch updated tags
    tags_statement = (
        select(Tag.name)
        .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
        .where(VideoTagAssociation.video_id == video.id)
    )
    tags = session.exec(tags_statement).all()
    public_video = VideoPublic(**video.model_dump(), tag_names=tags)
    return public_video


@router.delete("/{id}", response_model=Message)
def delete_video(session: SessionDep, current_user: CurrentUser, id: int) -> Any:
    """
    Soft delete a video by removing user association and unlinking from projects.
    Tags are preserved for potential recovery.
    """
    video = session.get(Video, id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    
    # only owner can delete it
    if video.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Not enough permissions"
        )
    
    # Remove all project associations
    project_associations = session.exec(
        select(ProjectVideoAssociation)
        .where(ProjectVideoAssociation.video_id == video.id)
    ).all()
    
    for association in project_associations:
        session.delete(association)
    
    # Remove user association (tags are preserved)
    video.user_id = None
    session.add(video)
    session.commit()
    return Message(message="Video soft deleted: removed from user and projects, tags preserved")


@router.post("/{video_id}/tags", response_model=Message)
def add_tags_to_video(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    video_id: int,
    tag_names: List[str] = Body(...) 
) -> Any:
    """
    Add multiple tags to a video. Create the tags if they don't exist.
    """
    video = session.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    if not current_user.is_superuser and (video.user_id != current_user.id or video.user_id is None):
        raise HTTPException(status_code=400, detail="Not enough permissions")

    for tag_name in tag_names:
        tag = session.exec(select(Tag).where(Tag.name == tag_name)).one_or_none()
        if not tag:
            tag = Tag(name=tag_name)
            session.add(tag)
            session.commit()
            session.refresh(tag)

        association = VideoTagAssociation(video_id=video_id, tag_id=tag.id)
        session.add(association)

    session.commit()
    session.refresh(video)
    
    return Message(message="Tag added")


@router.delete("/{video_id}/tags", response_model=Message)
def remove_tags_from_video(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    video_id: int,
    tag_names: List[str] = Query(...)
) -> Any:
    """
    Remove multiple tags from a video and delete unused tags.
    """
    video = session.get(Video, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found")
    if not current_user.is_superuser and (video.user_id != current_user.id or video.user_id is None):
        raise HTTPException(status_code=400, detail="Not enough permissions")

    for tag_name in tag_names:
        tag = session.exec(select(Tag).where(Tag.name == tag_name)).one_or_none()
        if not tag:
            raise HTTPException(status_code=404, detail=f"Tag '{tag_name}' not found")

        association = session.exec(
            select(VideoTagAssociation)
            .where(VideoTagAssociation.video_id == video_id)
            .where(VideoTagAssociation.tag_id == tag.id)
        ).one_or_none()

        if not association:
            raise HTTPException(status_code=404, detail=f"Tag association for '{tag_name}' not found")

        session.delete(association)

        # Check if the tag is still associated with any videos
        remaining_associations = session.exec(
            select(VideoTagAssociation).where(VideoTagAssociation.tag_id == tag.id)
        ).first()

        if not remaining_associations:
            # If no associations remain, delete the tag
            session.delete(tag)

    session.commit()
    session.refresh(video)
    return Message(message="Tags removed and unused tags deleted")


@router.post("/search", response_model=VideosPublic)
def search_videos(
    session: SessionDep,
    current_user: CurrentUser,
    search_params: VideoUpdate,
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Search videos based on VideoUpdate fields.
    """
    if not current_user.is_superuser:
        query = select(Video).where(Video.user_id == current_user.id)
    else:
        query = select(Video)

    # Create a list to store our filter conditions
    filters = []

    for field, value in search_params.model_dump(exclude_unset=True).items():
        if value is not None:
            if field == 'tags':
                for tag in value:
                    subquery = (
                        select(VideoTagAssociation.video_id)
                        .join(Tag)
                        .where(Tag.name == tag)
                    )
                    filters.append(Video.id.in_(subquery))
            elif field in ['title', 'description', 'game_id']:
                # Use ILIKE for case-insensitive partial matching
                filters.append(getattr(Video, field).ilike(f"%{value}%"))
            else:
                # For other fields, use exact matching
                filters.append(getattr(Video, field) == value)

    # Apply all filters
    if filters:
        query = query.where(and_(*filters))

    # Order by descending video ID
    query = query.order_by(Video.id.desc())

    # Count total results
    count_query = select(func.count()).select_from(query.subquery())
    total_count = session.exec(count_query).one()

    # Apply pagination
    query = query.offset(skip).limit(limit)

    videos = session.exec(query).all()

    public_videos = []
    for video in videos:
        tags_statement = (
            select(Tag)
            .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
            .where(VideoTagAssociation.video_id == video.id)
        )
        tags = session.exec(tags_statement).all()
        tag_names = [tag.name for tag in tags]
        public_video = VideoPublic(**video.model_dump(), tag_names=tag_names)
        public_videos.append(public_video)

    return VideosPublic(data=public_videos, count=total_count)


@router.post('/generate_link')
def generate_link(
    video_file: UploadFile,
    thumbnail_file: UploadFile
):
    date = datetime.now().strftime("%m%d%y")
    request_uid = f"{date}-{uuid.uuid4()}"
    
    try:
        # Upload the file and get the URL
        upload_file_to_blob_storage(video_file, request_uid, container_name="share", playable=True, thumbnail_file=thumbnail_file)
        message = {
            "data": {
                "requestId": request_uid
            },
            "status": "success"
        }
        return message
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/team/{team_id}", response_model=VideosPublic)
def read_team_videos(
    team_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Retrieve all videos from users belonging to a specific team.
    Only team members can access their team's videos.
    """
    # Check if current user is a member of this team
    membership = session.exec(
        select(TeamMembership)
        .where(TeamMembership.team_id == team_id)
        .where(TeamMembership.user_id == current_user.id)
    ).first()
    
    if not membership:
        raise HTTPException(
            status_code=403,
            detail="Access denied. You must be a team member to view team videos."
        )

    # Get all user IDs from the team
    team_members_statement = (
        select(TeamMembership.user_id)
        .where(TeamMembership.team_id == team_id)
    )
    team_member_ids = session.exec(team_members_statement).all()

    # Count total videos from team members
    count_statement = (
        select(func.count())
        .select_from(Video)
        .where(Video.user_id.in_(team_member_ids))
    )
    count = session.exec(count_statement).one()

    # Get videos from team members with pagination
    statement = (
        select(Video)
        .where(Video.user_id.in_(team_member_ids))
        .order_by(Video.id.desc())
        .offset(skip)
        .limit(limit)
    )
    videos = session.exec(statement).all()

    # Fetch tags for each video
    public_videos = []
    for video in videos:
        tags_statement = (
            select(Tag)
            .join(VideoTagAssociation, VideoTagAssociation.tag_id == Tag.id)
            .where(VideoTagAssociation.video_id == video.id)
        )
        tags = session.exec(tags_statement).all()
        tag_names = [tag.name for tag in tags]
        
        # Create public video object with tags
        public_video = VideoPublic(**video.model_dump(), tag_names=tag_names)
        public_videos.append(public_video)

    return VideosPublic(data=public_videos, count=count)



