import logging
from typing import Any
from fastapi import APIRouter, Depends, HTTPException
from app.models import Session, SessionCreate, SessionUpdate, SessionPublic
from app.api.deps import CurrentUser, SessionDep

router = APIRouter()

@router.post("/", response_model=SessionPublic)
def create_session(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    session_in: SessionCreate
) -> Any:
    """
    Create new session.
    """
    user_session = Session.from_orm(session_in)
    user_session.user_id = current_user.id
    session.add(user_session)
    session.commit()
    session.refresh(user_session)
    return user_session


@router.put("/{id}", response_model=SessionPublic)
def update_session(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    id: int,
    session_in: SessionUpdate
) -> Any:
    """
    Update a session.
    """
    logging.info(f"Received data for update: {session_in}")
    user_session = session.get(Session, id)
    if not user_session:
        raise HTTPException(status_code=404, detail="Session not found")
    if not current_user.is_superuser and (user_session.user_id != current_user.id):
        raise HTTPException(status_code=400, detail="Not enough permissions")
    
    session_data = session_in.dict(exclude_unset=True)
    for key, value in session_data.items():
        setattr(user_session, key, value)
    
    session.add(user_session)
    session.commit()
    session.refresh(user_session)
    return user_session
