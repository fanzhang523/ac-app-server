from typing import Any

from fastapi import APIRouter, HTTPException
from sqlmodel import Session, select

from app.api.deps import CurrentUser, SessionDep
from app.models import Survey, SurveyCreate, SurveyPublic, SurveyUpdate, Message, User

router = APIRouter()

@router.get("/", response_model=SurveyPublic)
def read_survey(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Retrieve the current user's survey.
    """
    survey = session.exec(select(Survey).where(Survey.user_id == current_user.id)).one_or_none()
    if not survey:
        raise HTTPException(status_code=404, detail="Survey not found")
    return survey


@router.post("/", response_model=SurveyPublic)
def create_survey(
    *, session: SessionDep, current_user: CurrentUser, survey_in: SurveyCreate
) -> Any:
    """
    Create new survey for the current user.
    """
    existing_survey = session.exec(select(Survey).where(Survey.user_id == current_user.id)).one_or_none()
    if existing_survey:
        raise HTTPException(status_code=400, detail="The user already has a survey.")
    
    survey = Survey.from_orm(survey_in)
    survey.user_id = current_user.id
    session.add(survey)
    
    # Extract and save sports type to user record
    sports_type = survey_in.which_sports.lower().strip()
    # Normalize the sports type value
    valid_sports = ['basketball', 'soccer', 'football', 'volleyball', 'lacrosse', 'tennis', 'others']
    if sports_type in valid_sports:
        current_user.selected_sports_type = sports_type
        session.add(current_user)
    
    session.commit()
    session.refresh(survey)
    return survey


@router.put("/", response_model=SurveyPublic)
def update_survey(
    *, session: SessionDep, current_user: CurrentUser, survey_in: SurveyUpdate
) -> Any:
    """
    Update the current user's survey.
    """
    survey = session.exec(select(Survey).where(Survey.user_id == current_user.id)).one_or_none()
    if not survey:
        raise HTTPException(status_code=404, detail="Survey not found")

    survey_data = survey_in.dict(exclude_unset=True)
    for key, value in survey_data.items():
        setattr(survey, key, value)
    
    # Extract and save sports type to user record if which_sports is being updated
    if survey_in.which_sports:
        sports_type = survey_in.which_sports.lower().strip()
        # Normalize the sports type value
        valid_sports = ['basketball', 'soccer', 'football', 'volleyball', 'lacrosse', 'tennis', 'others']
        if sports_type in valid_sports:
            current_user.selected_sports_type = sports_type
            session.add(current_user)
    
    session.add(survey)
    session.commit()
    session.refresh(survey)
    return survey


@router.delete("/", response_model=Message)
def delete_survey(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Delete the current user's survey.
    """
    survey = session.exec(select(Survey).where(Survey.user_id == current_user.id)).one_or_none()
    if not survey:
        raise HTTPException(status_code=404, detail="Survey not found")
    
    session.delete(survey)
    session.commit()
    return Message(message="Survey deleted successfully")
