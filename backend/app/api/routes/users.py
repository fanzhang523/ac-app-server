from datetime import timedelta
from typing import Any, List

from app.core import security
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import col, delete, func, select

from app import crud
from app.api.deps import (
    CurrentUser,
    SessionDep,
    get_current_active_superuser,
)
from app.core.config import settings
from app.core.security import get_password_hash, verify_password
from app.models import (
    Token,
    Video,
    Item,
    Message,
    UpdatePassword,
    User,
    UserCreate,
    UserPublic,
    UserVerify,
    UserRegister,
    UsersPublic,
    UserUpdate,
    UserUpdateMe,
    Team,
    TeamMembership,
    TeamPublic,
    ProductInterestCreate,
    ProductInterest,
    Product
)
from app.utils import generate_new_account_email, send_email

router = APIRouter()

@router.get(
    "/",
    dependencies=[Depends(get_current_active_superuser)],
    response_model=UsersPublic,
)
def read_users(session: SessionDep, skip: int = 0, limit: int = 100) -> Any:
    """
    Retrieve users.
    """

    count_statement = select(func.count()).select_from(User)
    count = session.exec(count_statement).one()

    statement = select(User).offset(skip).limit(limit)
    users = session.exec(statement).all()

    return UsersPublic(data=users, count=count)


@router.post(
    "/", dependencies=[Depends(get_current_active_superuser)], response_model=UserPublic
)
def create_user(*, session: SessionDep, user_in: UserCreate) -> Any:
    """
    Create new user.
    """
    user = crud.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system.",
        )

    user = crud.create_user(session=session, user_create=user_in)
    
    # Create root folders for new user
    from app.api.utils.folder_utils import ensure_root_folders
    ensure_root_folders(session, user.id)

    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token=security.create_access_token(
            user.id, expires_delta=access_token_expires
        )
    if settings.emails_enabled and user_in.email:
        email_data = generate_new_account_email(
            email_to=user_in.email, username=user_in.email, verification_link=f"https://creator.athleo.ai/verify?token={access_token}"
        )
        send_email(
            email_to=user_in.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
    return user


@router.patch("/me", response_model=UserPublic)
def update_user_me(
    *, session: SessionDep, user_in: UserUpdateMe, current_user: CurrentUser
) -> Any:
    """
    Update own user.
    """

    if user_in.email:
        existing_user = crud.get_user_by_email(session=session, email=user_in.email)
        if existing_user and existing_user.id != current_user.id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )
    user_data = user_in.dict(exclude_unset=True)
    for key, value in user_data.items():
        setattr(current_user, key, value)
    session.add(current_user)
    session.commit()
    session.refresh(current_user)
    return current_user


@router.patch("/me/password", response_model=Message)
def update_password_me(
    *, session: SessionDep, body: UpdatePassword, current_user: CurrentUser
) -> Any:
    """
    Update own password.
    """
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect password")
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=400, detail="New password cannot be the same as the current one"
        )
    hashed_password = get_password_hash(body.new_password)
    current_user.hashed_password = hashed_password
    session.add(current_user)
    session.commit()
    return Message(message="Password updated successfully")


@router.get("/me", response_model=UserPublic)
def read_user_me(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Get current user with their teams.
    """
    # Ensure user has root folders (for existing users)
    from app.api.utils.folder_utils import ensure_root_folders
    ensure_root_folders(session, current_user.id)
    
    # Get team memberships for the current user
    statement = select(Team, TeamMembership).join(
        TeamMembership, Team.id == TeamMembership.team_id
    ).where(TeamMembership.user_id == current_user.id)
    
    results = session.exec(statement).all()
    
    # Create a dictionary representation of the current user
    user_dict = current_user.model_dump()
    
    # Check if user has filled in survey
    user_dict["is_survey_completed"] = current_user.survey is not None

    # Get the most recent product interest for this user
    product_interest_statement = (
        select(ProductInterest)
        .where(ProductInterest.user_id == current_user.id)
        .order_by(ProductInterest.interested_at.desc())
        .limit(1)
    )
    most_recent_interest = session.exec(product_interest_statement).first()
    user_dict["interested_product_id"] = most_recent_interest.product_id if most_recent_interest else None
    
    
    # Convert teams to TeamPublic format and add to user dict
    teams = []
    for team, membership in results:
        team_dict = TeamPublic(
            id=team.id,
            name=team.name,
            description=team.description,
            created_at=team.created_at,
        )
        teams.append(team_dict)
    
    # Return UserPublic model
    return UserPublic(**user_dict)


@router.delete("/me", response_model=Message)
def delete_user_me(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Delete own user.
    """
    if current_user.is_superuser:
        raise HTTPException(
            status_code=403, detail="Super users are not allowed to delete themselves"
        )
    statement = delete(Item).where(col(Item.user_id) == current_user.id)
    session.exec(statement)  # type: ignore
    statement = delete(Video).where(col(Video.user_id) == current_user.id)
    session.exec(statement)
    session.delete(current_user)
    session.commit()
    return Message(message="User deleted successfully")


@router.post("/signup", response_model=Token)
def register_user(session: SessionDep, user_in: UserRegister) -> Any:
    """
    Create new user without the need to be logged in.
    """
    if not settings.USERS_OPEN_REGISTRATION:
        raise HTTPException(
            status_code=403,
            detail="Open user registration is forbidden on this server",
        )
    user = crud.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system",
        )
    user_create = UserCreate(**user_in.dict())
    user = crud.create_user(session=session, user_create=user_create)
    
    # Create root folders for new user
    from app.api.utils.folder_utils import ensure_root_folders
    ensure_root_folders(session, user.id)
    
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token=security.create_access_token(
            user.id, expires_delta=access_token_expires
        )
    
    if settings.emails_enabled and user_in.email:
        email_data = generate_new_account_email(
            email_to=user_in.email, username=user_in.email, verification_link=f"https://creator.athleo.ai/verify?token={access_token}"
        )
        send_email(
            email_to=user_in.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
        
    return Token(
        access_token=access_token,
    )
    
    
@router.post("/send-verification", response_model=Message)
def send_user_verification(session: SessionDep, user_in: UserVerify) -> Any:
    """
    Resend verification email
    """
    user = crud.get_user_by_email(session=session, email=user_in.email)
    if not user:
        raise HTTPException(
            status_code=404,
            detail="The user with this email does not exist in the system",
        )
    if user.is_verified:
        raise HTTPException(
            status_code=400,
            detail="The user is already verified",
        )
    
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    verification_token=security.create_access_token(
            user.id, expires_delta=access_token_expires
        )

    
    if settings.emails_enabled and user_in.email:
        email_data = generate_new_account_email(
            email_to=user_in.email, username=user_in.email, verification_link=f"https://creator.athleo.ai/verify?token={verification_token}"
        )
        send_email(
            email_to=user_in.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
        
    return Message(message="Verification email sent")

@router.get("/{user_id}", response_model=UserPublic)
def read_user_by_id(
    user_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    """
    Get a specific user by id.
    """
    user = session.get(User, user_id)
    if user == current_user:
        return user
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="The user doesn't have enough privileges",
        )
    return user


@router.patch(
    "/{user_id}",
    dependencies=[Depends(get_current_active_superuser)],
    response_model=UserPublic,
)
def update_user(
    *,
    session: SessionDep,
    user_id: int,
    user_in: UserUpdate,
) -> Any:
    """
    Update a user.
    """

    db_user = session.get(User, user_id)
    if not db_user:
        raise HTTPException(
            status_code=404,
            detail="The user with this id does not exist in the system",
        )
    if user_in.email:
        existing_user = crud.get_user_by_email(session=session, email=user_in.email)
        if existing_user and existing_user.id != user_id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )

    for key, value in user_in.dict(exclude_unset=True).items():
        setattr(db_user, key, value)
    
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


@router.delete("/{user_id}", dependencies=[Depends(get_current_active_superuser)])
def delete_user(
    session: SessionDep, current_user: CurrentUser, user_id: int
) -> Message:
    """
    Delete a user.
    """
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user == current_user:
        raise HTTPException(
            status_code=403, detail="Super users are not allowed to delete themselves"
        )
    statement = delete(Item).where(col(Item.user_id) == user_id)
    session.exec(statement)  # type: ignore
    statement = delete(Video).where(col(Video.user_id) == user_id)
    session.exec(statement)
    session.delete(user)
    session.commit()
    return Message(message="User deleted successfully")
 
 
@router.post("/generate-api-key", response_model=UserPublic)
def generate_api_key(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Generate an API key for the user.
    """
    
    api_key = security.generate_api_key()
    current_user.api_key = api_key
    session.add(current_user)
    session.commit()
    session.refresh(current_user)
    
    return current_user


@router.get("/{user_id}/teams", response_model=List[TeamPublic])
def get_user_teams(user_id: int, session: SessionDep) -> List[TeamPublic]:
    """
    Get all teams of a user from the team membership table.
    """
    # Get all team memberships for the user
    memberships = session.exec(
        select(TeamMembership)
        .where(TeamMembership.user_id == user_id)
    ).all()
    
    team_ids = [m.team_id for m in memberships]
    
    # Get all teams
    teams = session.exec(
        select(Team)
        .where(Team.id.in_(team_ids))
    ).all()
    
    result_teams = []
    for team in teams:
        # Get all members for this team
        team_members = session.exec(
            select(TeamMembership, User)
            .join(User, TeamMembership.user_id == User.id)
            .where(TeamMembership.team_id == team.id)
        ).all()
        
        # Separate members and managers
        members = []
        managers = []
        for membership, user in team_members:
            member_data = {
                "user_id": user.id,
                "team_id": team.id,
                "role": membership.role,
                "joined_at": team.created_at,  # or membership.created_at if available
                "user_email": user.email,
                "user_full_name": user.full_name
            }
            if membership.role == "manager":
                managers.append(member_data)
            else:
                members.append(member_data)
        
        # Create TeamPublic object
        team_public = TeamPublic(
            id=team.id,
            name=team.name,
            description=team.description,
            created_at=team.created_at,
            members=members,
            managers=managers
        )
        result_teams.append(team_public)
    
    return result_teams


@router.get("/search/{username}", response_model=UserPublic)
def search_user(session: SessionDep, username: str) -> Any:
    """
    Search for a user by username.
    """
    user = crud.get_user_by_username(session=session, username=username)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.patch("/me/product", response_model=Message)
def express_product_interest(
    session: SessionDep, 
    current_user: CurrentUser, 
    product_request: ProductInterestCreate
) -> Any:
    """
    Record user interest in a product (fakedoor for product purchases).
    This endpoint captures user intent to upgrade and sends a notification email.
    """
    # Verify the product exists
    product = session.get(Product, product_request.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    # Create product interest record
    product_interest = ProductInterest(
        user_id=current_user.id,
        product_id=product_request.product_id
    )
    
    session.add(product_interest)
    session.commit()
    session.refresh(product_interest)
    
    return Message(message=f"Interest in {product.name} recorded successfully. We'll be in touch soon!")