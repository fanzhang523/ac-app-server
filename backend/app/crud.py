from datetime import datetime
from typing import Any

from sqlmodel import Session, select

from app.core.security import get_password_hash, verify_password
from app.models import Item, ItemCreate, User, UserCreate, UserUpdate, Video, VideoCreate, UserCreateOAuth


def create_user(*, session: Session, user_create: UserCreate) -> User:
    db_obj = User.model_validate(
        user_create, update={"hashed_password": get_password_hash(user_create.password),
                             "signup_dt": datetime.now()}
    )
    session.add(db_obj)
    session.commit()
    session.refresh(db_obj)
    return db_obj


def update_user(*, session: Session, db_user: User, user_in: UserUpdate) -> Any:
    user_data = user_in.model_dump(exclude_unset=True)
    extra_data = {}
    if "password" in user_data:
        password = user_data["password"]
        hashed_password = get_password_hash(password)
        extra_data["hashed_password"] = hashed_password
    db_user.sqlmodel_update(user_data, update=extra_data)
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


def get_user_by_email(*, session: Session, email: str) -> User | None:
    statement = select(User).where(User.email == email)
    session_user = session.exec(statement).first()
    return session_user


def get_user_by_username(*, session: Session, username: str) -> User | None:
    statement = select(User).where(User.username == username)
    session_user = session.exec(statement).first()
    return session_user


def authenticate(*, session: Session, email: str, password: str) -> User | None:
    db_user = get_user_by_email(session=session, email=email)
    if not db_user:
        return None
    if not verify_password(password, db_user.hashed_password):
        return None
    return db_user


def create_item(*, session: Session, item_in: ItemCreate, owner_id: int) -> Item:
    db_item = Item.model_validate(item_in, update={"owner_id": owner_id})
    session.add(db_item)
    session.commit()
    session.refresh(db_item)
    return db_item


def create_video(*, session: Session, video_in: VideoCreate, owner_id: int) -> Video:
    db_video = Video.model_validate(video_in, update={"owner_id": owner_id})
    session.add(db_video)
    session.commit()
    session.refresh(db_video)
    return db_video


def get_user_by_oauth_provider(
    *, session: Session, provider: str, provider_id: str
) -> User | None:
    """Get user by OAuth provider and provider ID"""
    statement = select(User).where(
        User.oauth_provider == provider,
        User.oauth_provider_id == provider_id
    )
    result = session.exec(statement)
    return result.first()


def create_user_oauth(*, session: Session, user_create: UserCreateOAuth) -> User:
    """Create a new user from OAuth provider data"""
    # Generate a random password for OAuth users (they won't use it)
    import secrets
    random_password = secrets.token_urlsafe(32)
    
    db_obj = User.model_validate(
        user_create, 
        update={
            "hashed_password": get_password_hash(random_password),
            "signup_dt": datetime.now(),
            "is_verified": True,  # OAuth users are pre-verified
            "has_password": False  # OAuth users don't have a real password
        }
    )
    session.add(db_obj)
    session.commit()
    session.refresh(db_obj)
    return db_obj
