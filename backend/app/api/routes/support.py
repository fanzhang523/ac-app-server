from fastapi import APIRouter
from app.models import SupportCreate, Support, Message
from app.api.deps import SessionDep, CurrentUser

router = APIRouter()

@router.post("/")
def create_support_ticket(
    *, session: SessionDep, current_user: CurrentUser, support_in: SupportCreate
) -> Message:
    """
    Create a new support ticket.
    """
    support = Support.model_validate(support_in)
    support.user_id = current_user.id
    session.add(support)
    session.commit()
    session.refresh(support)
    
    return Message(message="Support ticket created")


