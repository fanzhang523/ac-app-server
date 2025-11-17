from typing import Any, List, Optional
from fastapi import APIRouter, HTTPException, Query
from sqlmodel import func, select
from sqlalchemy import and_

from app.api.deps import CurrentUser, SessionDep
from app.models import (
    Collection,
    CollectionCreate,
    CollectionUpdate,
    CollectionPublic,
    CollectionsPublic,
    CollectionType,
    Video,
    Message
)

router = APIRouter()


@router.get("/", response_model=CollectionsPublic)
def read_collections(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,
    limit: int = 100,
    collection_type: Optional[CollectionType] = None,
    parent_id: Optional[int] = None
) -> Any:
    """
    Retrieve collections for the current user.
    Optionally filter by collection_type or parent_id.
    """
    # Build base query
    statement = select(Collection).where(Collection.user_id == current_user.id)
    
    # Apply filters
    if collection_type:
        statement = statement.where(Collection.collection_type == collection_type)
    
    if parent_id is not None:
        statement = statement.where(Collection.parent_id == parent_id)
    elif parent_id is None and collection_type:
        # If no parent_id specified but collection_type is, show root level
        statement = statement.where(Collection.parent_id.is_(None))
    
    # Count total
    count_statement = select(func.count()).select_from(statement.subquery())
    count = session.exec(count_statement).one()
    
    # Get paginated results
    statement = statement.order_by(Collection.created_at.desc()).offset(skip).limit(limit)
    collections = session.exec(statement).all()
    
    # Build public response with video counts and children
    public_collections = []
    for collection in collections:
        # Count videos in this collection
        video_count_statement = select(func.count()).select_from(Video).where(
            Video.collection_id == collection.id
        )
        video_count = session.exec(video_count_statement).one()
        
        # Get immediate children
        children_statement = select(Collection).where(
            and_(
                Collection.parent_id == collection.id,
                Collection.user_id == current_user.id
            )
        )
        children = session.exec(children_statement).all()
        children_public = [
            CollectionPublic(**child.model_dump(), video_count=0, children=[])
            for child in children
        ]
        
        public_collection = CollectionPublic(
            **collection.model_dump(),
            video_count=video_count,
            children=children_public
        )
        public_collections.append(public_collection)
    
    return CollectionsPublic(data=public_collections, count=count)


@router.get("/{collection_id}", response_model=CollectionPublic)
def read_collection(
    session: SessionDep,
    current_user: CurrentUser,
    collection_id: int
) -> Any:
    """
    Get a specific collection by ID.
    """
    collection = session.get(Collection, collection_id)
    
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    
    # Check ownership
    if collection.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Count videos
    video_count_statement = select(func.count()).select_from(Video).where(
        Video.collection_id == collection_id
    )
    video_count = session.exec(video_count_statement).one()
    
    # Get children
    children_statement = select(Collection).where(Collection.parent_id == collection_id)
    children = session.exec(children_statement).all()
    children_public = [
        CollectionPublic(**child.model_dump(), video_count=0, children=[])
        for child in children
    ]
    
    return CollectionPublic(
        **collection.model_dump(),
        video_count=video_count,
        children=children_public
    )


@router.post("/", response_model=CollectionPublic)
def create_collection(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    collection_in: CollectionCreate
) -> Any:
    """
    Create a new collection.
    """
    # Validate parent collection exists if parent_id is provided
    if collection_in.parent_id:
        parent = session.get(Collection, collection_in.parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="Parent collection not found")
        if parent.user_id != current_user.id:
            raise HTTPException(status_code=403, detail="Parent collection does not belong to you")
    
    # Create collection
    collection = Collection.model_validate(
        collection_in,
        update={"user_id": current_user.id}
    )
    
    session.add(collection)
    session.commit()
    session.refresh(collection)
    
    return CollectionPublic(
        **collection.model_dump(),
        video_count=0,
        children=[]
    )


@router.put("/{collection_id}", response_model=CollectionPublic)
def update_collection(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    collection_id: int,
    collection_in: CollectionUpdate
) -> Any:
    """
    Update a collection.
    """
    collection = session.get(Collection, collection_id)
    
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    
    if collection.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Validate parent collection if being changed
    if collection_in.parent_id:
        # Prevent circular reference
        if collection_in.parent_id == collection_id:
            raise HTTPException(status_code=400, detail="Collection cannot be its own parent")
        
        parent = session.get(Collection, collection_in.parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="Parent collection not found")
        if parent.user_id != current_user.id:
            raise HTTPException(status_code=403, detail="Parent collection does not belong to you")
    
    # Update fields
    update_data = collection_in.model_dump(exclude_unset=True)
    collection.sqlmodel_update(update_data)
    
    session.add(collection)
    session.commit()
    session.refresh(collection)
    
    # Get video count and children for response
    video_count_statement = select(func.count()).select_from(Video).where(
        Video.collection_id == collection_id
    )
    video_count = session.exec(video_count_statement).one()
    
    children_statement = select(Collection).where(Collection.parent_id == collection_id)
    children = session.exec(children_statement).all()
    children_public = [
        CollectionPublic(**child.model_dump(), video_count=0, children=[])
        for child in children
    ]
    
    return CollectionPublic(
        **collection.model_dump(),
        video_count=video_count,
        children=children_public
    )


@router.delete("/{collection_id}", response_model=Message)
def delete_collection(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    collection_id: int,
    move_videos_to: Optional[int] = Query(None, description="Collection ID to move videos to, or null for root")
) -> Any:
    """
    Delete a collection.
    Videos can be moved to another collection or to root level (no collection).
    Child collections will be moved to parent or root.
    """
    collection = session.get(Collection, collection_id)
    
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    
    if collection.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Validate target collection if specified
    if move_videos_to is not None:
        target_collection = session.get(Collection, move_videos_to)
        if not target_collection:
            raise HTTPException(status_code=404, detail="Target collection not found")
        if target_collection.user_id != current_user.id:
            raise HTTPException(status_code=403, detail="Target collection does not belong to you")
    
    # Move videos to target collection or root
    videos_statement = select(Video).where(Video.collection_id == collection_id)
    videos = session.exec(videos_statement).all()
    for video in videos:
        video.collection_id = move_videos_to
        session.add(video)
    
    # Move child collections to parent or root
    children_statement = select(Collection).where(Collection.parent_id == collection_id)
    children = session.exec(children_statement).all()
    for child in children:
        child.parent_id = collection.parent_id  # Move to grandparent or root
        session.add(child)
    
    # Delete the collection
    session.delete(collection)
    session.commit()
    
    return Message(message="Collection deleted successfully")


@router.get("/{collection_id}/videos", response_model=Any)
def get_collection_videos(
    session: SessionDep,
    current_user: CurrentUser,
    collection_id: int,
    skip: int = 0,
    limit: int = 100
) -> Any:
    """
    Get all videos in a specific collection.
    """
    collection = session.get(Collection, collection_id)
    
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    
    if collection.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    # Get videos
    count_statement = select(func.count()).select_from(Video).where(
        Video.collection_id == collection_id
    )
    count = session.exec(count_statement).one()
    
    statement = (
        select(Video)
        .where(Video.collection_id == collection_id)
        .order_by(Video.video_upload_dt.desc())
        .offset(skip)
        .limit(limit)
    )
    videos = session.exec(statement).all()
    
    return {
        "data": videos,
        "count": count
    }

