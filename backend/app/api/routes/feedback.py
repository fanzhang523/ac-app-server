from fastapi import APIRouter
from app.models import FeedbackCreate, Feedback
from app.api.deps import SessionDep, CurrentUser
from app.models import Message

router = APIRouter()

@router.post("/")
def create_feedback(
    *, session: SessionDep, current_user: CurrentUser, feedback_in: FeedbackCreate
) -> Message:
    """
    Create a new feedback.
    """
    feedback = Feedback.from_orm(feedback_in)
    feedback.user_id = current_user.id
    session.add(feedback)
    session.commit()
    session.refresh(feedback)
    
    return Message(message="Feedback submitted")