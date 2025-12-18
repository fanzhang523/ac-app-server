"""Utility functions for folder management."""

from typing import Tuple
from fastapi import HTTPException
from sqlmodel import Session, select

from app.models import Folder, FolderType, FolderCategory


def ensure_root_folders(session: Session, user_id: int) -> Tuple[Folder, Folder]:
    """
    Ensure user has both SOURCE and CLIP root folders.
    Creates them if they don't exist.
    
    Args:
        session: Database session
        user_id: User ID to create folders for
        
    Returns:
        Tuple of (source_root_folder, clip_root_folder)
    """
    # Check for existing root folders
    source_root = session.exec(
        select(Folder).where(
            Folder.user_id == user_id,
            Folder.type == FolderType.ROOT,
            Folder.category == FolderCategory.SOURCE
        )
    ).first()
    
    clip_root = session.exec(
        select(Folder).where(
            Folder.user_id == user_id,
            Folder.type == FolderType.ROOT,
            Folder.category == FolderCategory.CLIP
        )
    ).first()
    
    # Create SOURCE root if missing
    if not source_root:
        source_root = Folder(
            name="Source Videos",
            description="Root folder for source videos",
            type=FolderType.ROOT,
            category=FolderCategory.SOURCE,
            user_id=user_id,
            parent_id=None
        )
        session.add(source_root)
    
    # Create CLIP root if missing
    if not clip_root:
        clip_root = Folder(
            name="Clips",
            description="Root folder for clips",
            type=FolderType.ROOT,
            category=FolderCategory.CLIP,
            user_id=user_id,
            parent_id=None
        )
        session.add(clip_root)
    
    session.commit()
    session.refresh(source_root)
    session.refresh(clip_root)
    
    return source_root, clip_root


def validate_folder_ownership(session: Session, folder_id: int, user_id: int) -> Folder:
    """
    Validate that a folder exists and belongs to the user.
    
    Args:
        session: Database session
        folder_id: Folder ID to validate
        user_id: User ID to check ownership
        
    Returns:
        Folder object if valid
        
    Raises:
        HTTPException: 404 if not found, 403 if not owned
    """
    folder = session.get(Folder, folder_id)
    
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")
    
    if folder.user_id != user_id:
        raise HTTPException(status_code=403, detail="Not enough permissions")
    
    return folder


def validate_category_match(parent_folder: Folder, child_category: FolderCategory) -> None:
    """
    Validate that child category matches parent folder's category.
    
    Args:
        parent_folder: Parent folder object
        child_category: Category of child (folder or video)
        
    Raises:
        HTTPException: 400 if categories don't match
    """
    if parent_folder.category != child_category:
        raise HTTPException(
            status_code=400,
            detail=f"Category mismatch: parent is {parent_folder.category.value}, "
                   f"child is {child_category.value}. They must match."
        )


def check_circular_reference(session: Session, folder_id: int, new_parent_id: int) -> None:
    """
    Check if moving a folder would create a circular reference.
    
    Args:
        session: Database session
        folder_id: Folder being moved
        new_parent_id: Proposed new parent
        
    Raises:
        HTTPException: 400 if circular reference detected
    """
    if folder_id == new_parent_id:
        raise HTTPException(
            status_code=400,
            detail="Folder cannot be its own parent"
        )
    
    # Walk up the parent chain to check for circular reference
    current_id = new_parent_id
    visited = {folder_id}
    
    while current_id is not None:
        if current_id in visited:
            raise HTTPException(
                status_code=400,
                detail="Circular reference detected: folder cannot be moved under its own descendant"
            )
        visited.add(current_id)
        
        parent = session.get(Folder, current_id)
        if not parent:
            break
        current_id = parent.parent_id

