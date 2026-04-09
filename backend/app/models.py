from enum import Enum
from sqlmodel import Field, SQLModel, Relationship, Column
from pydantic import EmailStr
from datetime import datetime, time
from typing import Any, Dict, List, Optional
from sqlalchemy import JSON, text, Index, UniqueConstraint
from uuid import uuid4, UUID

# =============================================================================
# Reusable Fields
# =============================================================================
email_field = Field(unique=True, index=True, max_length=255)
password_field = Field(min_length=8, max_length=40)
title_field = Field(min_length=1, max_length=255)

# =============================================================================
# Enums
# =============================================================================

class ProcessingStatus(str, Enum):
    SKIPPED = "skipped"
    PENDING = "pending"
    ONGOING = "ongoing"
    FINISHED = "finished"
    ERROR = "error"

class ProjectMode(str, Enum):
    PRIVATE = "private"
    SHARE = "share"
    PUBLIC = "public"

class ProjectRatio(str, Enum):
    RATIO_16_9 = "16_9"
    RATIO_9_16 = "9_16"
    RATIO_1_1 = "1_1"
    RATIO_4_3 = "4_3"
    RATIO_3_4 = "3_4"

class SportType(str, Enum):
    SOURCE = "source"
    BASKETBALL = "basketball"
    SOCCER = "soccer"
    FOOTBALL = "football"
    VOLLEYBALL = "volleyball"
    TENNIS = "tennis"
    LACROSSE = "lacrosse"
    OTHERS = "others"

class VideoType(str, Enum):
    SOURCE = "source"
    CLIP = "clip"

class PipelineType(str, Enum):
    STANDARD = "standard"
    AUTO_CLIP = "auto_clip"

class FolderType(str, Enum):
    ROOT = "root"
    CUSTOM = "custom"
    SYSTEM = "system"

class FolderCategory(str, Enum):
    SOURCE = "source"
    CLIP = "clip"

class InvoiceStatus(str, Enum):
    UNPAID = "unpaid"
    PAID = "paid"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"

class SubscriptionChangeType(str, Enum):
    CONVERSION = "conversion"      # Free to paid
    UPGRADE = "upgrade"            # Lower tier to higher tier
    DOWNGRADE = "downgrade"        # Higher tier to lower tier
    CANCELLATION = "cancellation"  # Cancelled
    REACTIVATION = "reactivation"  # Reactivated

class SubscriptionStatus(SQLModel):
    """Subscription pending action status"""
    action: SubscriptionChangeType  # CANCELLATION (pure Stripe) or DOWNGRADE (user chose Free)
    ends_at: datetime  # When the subscription will end


# =============================================================================
# Authentication Models
# =============================================================================
class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"

class TokenPayload(SQLModel):
    sub: int | None = None

class NewPassword(SQLModel):
    token: str
    new_password: str = password_field

class UpdatePassword(SQLModel):
    current_password: str = password_field
    new_password: str = password_field

# Generic message
class Message(SQLModel):
    message: str

# =============================================================================
# User Models
# =============================================================================
class UserBase(SQLModel):
    email: EmailStr = email_field
    phone: str | None = Field(default=None, max_length=255)
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    is_verified: bool = Field(default=False)  
    full_name: str | None = Field(default=None, max_length=255)
    username: str = Field(
        default_factory=lambda: f"user_{uuid4().hex[:8]}", 
        max_length=255,
        unique=True,
        index=True
    )
    tier: int | None = Field(default=1)
    signup_dt: datetime | None = Field(default_factory=datetime.now)
    trial_ends_at: datetime | None = Field(default=None, description="Manual trial end override; when NULL, defaults to signup_dt + 7 days")
    is_onboarded: bool | None = Field(default=False)
    is_agreement_accepted: bool | None = Field(default=False)
    is_rated: bool | None = Field(default=False)
    selected_sports_type: str | None = Field(default=None)
    api_key: str | None = Field(default=None)
    oauth_provider: str | None = Field(default=None, max_length=50)
    oauth_provider_id: str | None = Field(default=None, max_length=255, index=True)
    avatar_url: str | None = Field(default=None)
    product_id: UUID | None = Field(default=None, foreign_key="product.id", description="Current active subscription product")
    stripe_customer_id: str | None = Field(default=None, unique=True, index=True, max_length=255, description="Stripe customer ID")

class UserCreate(UserBase):
    password: str = password_field

class UserCreateOAuth(UserBase):
    """User creation model for OAuth users - no password required"""
    pass

class UserRegister(SQLModel):
    email: EmailStr = email_field
    phone: str | None = Field(default=None, max_length=255)
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    full_name: str | None = Field(default=None, max_length=255)
    password: str = password_field

class UserUpdate(SQLModel):
    """User update model - all fields optional for partial updates"""
    email: EmailStr | None = None
    phone: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    is_active: bool | None = None
    is_superuser: bool | None = None
    is_verified: bool | None = None
    full_name: str | None = None
    password: str | None = None

class UserVerify(UserBase):
    pass

class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=255)
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    is_verified: bool | None = Field(default=False)
    is_onboarded: bool | None = Field(default=False)
    is_agreement_accepted: bool | None = Field(default=False)
    is_rated: bool | None = Field(default=False)
    api_key: str | None = Field(default=None)
    selected_sports_type: str | None = Field(default=None)

class TeamMembership(SQLModel, table=True):
    team_id: int = Field(foreign_key="team.id", primary_key=True)
    user_id: int = Field(foreign_key="user.id", primary_key=True)
    role: str = Field(default="member")  # Can be "member" or "manager"
    joined_at: datetime = Field(default_factory=datetime.now)


# =============================================================================
# YouTube Connection Models
# =============================================================================
class YouTubeConnectionBase(SQLModel):
    channel_id: str = Field(max_length=255, index=True)
    channel_name: str | None = Field(default=None, max_length=255)
    channel_avatar: str | None = Field(default=None, max_length=500)
    scopes: str = Field(default="youtube.readonly", max_length=500)
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


class YouTubeConnection(YouTubeConnectionBase, table=True):
    __tablename__ = "youtube_connection"
    
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", unique=True, index=True)
    access_token: str = Field(max_length=2048)  # Encrypted at rest
    refresh_token: str = Field(max_length=2048)  # Encrypted at rest
    token_expires_at: datetime
    
    user: "User" = Relationship(back_populates="youtube_connection")


class YouTubeConnectionPublic(SQLModel):
    channel_id: str
    channel_name: str | None
    channel_avatar: str | None
    connected: bool = True


class YouTubeConnectRequest(SQLModel):
    code: str
    redirect_uri: str


class User(UserBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    hashed_password: str
    has_password: bool = Field(default=True)  # False for OAuth-only users
    teams: List["Team"] = Relationship(
        back_populates="members",
        link_model=TeamMembership
    )
    items: list["Item"] = Relationship(back_populates="user")
    videos: list["Video"] = Relationship(back_populates="user")
    audio: list["Audio"] = Relationship(back_populates="user")
    survey: "Survey" = Relationship(back_populates="user", sa_relationship_kwargs={"uselist": False})
    projects: list["Project"] = Relationship(back_populates="user")
    feedback: list["Feedback"] = Relationship(back_populates="user")
    session: list["Session"] = Relationship(back_populates="user")
    support: list["Support"] = Relationship(back_populates="user")
    export: list["Export"] = Relationship(back_populates="user")
    published_exports: List["PublishedExport"] = Relationship(back_populates="user")
    folders: list["Folder"] = Relationship(back_populates="user")
    youtube_connection: "YouTubeConnection" = Relationship(
        back_populates="user",
        sa_relationship_kwargs={"uselist": False}
    )
    # Stripe/subscription relationships
    product: Optional["Product"] = Relationship()
    invoices: List["Invoice"] = Relationship(back_populates="user")


class TeamBase(SQLModel):
    name: str = Field(max_length=255, description="Team name")
    description: str | None = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=datetime.now)


class TeamPublic(TeamBase):
    id: int
    managers: List["TeamMemberPublic"] = []
    members: List["TeamMemberPublic"] = []

class UserPublic(UserBase):
    id: int
    is_survey_completed: bool = False
    interested_product_id: UUID | None = None  # Fake door interest (deprecated)
    product_name: str | None = None  # Current subscription product name
    has_used_trial: bool = False  # True if user has ever converted (used their free trial)
    subscription_status: SubscriptionStatus | None = None  # Pending subscription action, null if active/normal
    has_password: bool = True  # False for OAuth-only users who haven't set a password
    is_on_trial: bool = False  # True if user is within the 7-day free trial window
    trial_ends_at: datetime | None = None  # When the trial expires (computed from signup_dt + 7 days)

class UserProductUpgrade(SQLModel):
    """Request model for upgrading user subscription"""
    product_id: UUID = Field(description="ID of the product to upgrade to")
    success_url: str = Field(max_length=500, description="URL to redirect on successful payment")
    cancel_url: str = Field(max_length=500, description="URL to redirect on cancelled payment")

class UserProductUpgradeResponse(SQLModel):
    """Response model for product upgrade request"""
    user: "UserPublic"
    stripe_checkout_url: str | None = Field(default=None, description="Stripe checkout session URL")
    is_subscription_update: bool = Field(default=False, description="True if updating existing subscription")
    message: str = Field(description="Description of what happened")
    has_password: bool = True

class UsersPublic(SQLModel):
    data: list[UserPublic]
    count: int
    
# =============================================================================
# Item Models
# =============================================================================

class ItemBase(SQLModel):
    title: str = title_field
    description: str | None = Field(default=None, max_length=255)

class ItemCreate(ItemBase):
    pass

class ItemUpdate(ItemBase):
    title: str | None = Field(default=None, min_length=1, max_length=255) 


class Item(ItemBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="items")


class ItemPublic(ItemBase):
    id: int
    user_id: int

class ItemsPublic(SQLModel):
    data: list[ItemPublic]
    count: int

# =============================================================================
# Team Models
# =============================================================================
class TeamCreate(TeamBase):
    pass

class TeamUpdate(TeamBase):
    pass

class Team(TeamBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    members: List["User"] = Relationship(
        back_populates="teams",
        link_model=TeamMembership
    )


class TeamMemberPublic(SQLModel):
    user_id: int
    team_id: int
    role: str
    joined_at: datetime
    user_email: str
    user_full_name: str | None

# =============================================================================
# Folder Models
# =============================================================================
class FolderBase(SQLModel):
    name: str = Field(max_length=255, description="Folder name")
    description: str | None = Field(default=None, max_length=500)
    type: FolderType = Field(default=FolderType.CUSTOM, description="Folder type")
    category: FolderCategory = Field(description="Source tree or Clip tree")
    created_at: datetime = Field(default_factory=datetime.now)

class FolderCreate(FolderBase):
    parent_id: int | None = Field(default=None, description="Parent folder ID")
    video_ids: List[int] | None = Field(default=None, description="Optional list of video IDs to add to folder")

class FolderUpdate(SQLModel):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    parent_id: int | None = Field(default=None)

class Folder(FolderBase, table=True):
    __tablename__ = "folder"
    __table_args__ = (
        Index("ix_folder_user_parent", "user_id", "parent_id"),
        Index("ix_folder_parent_id", "parent_id", "id"),
        UniqueConstraint("user_id", "parent_id", "name", name="uq_folder_user_parent_name"),
    )
    
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", nullable=False)
    parent_id: int | None = Field(default=None, foreign_key="folder.id", nullable=True)
    
    # Relationships
    user: Optional["User"] = Relationship(back_populates="folders")
    
    parent: Optional["Folder"] = Relationship(
        back_populates="children",
        sa_relationship_kwargs={
            "remote_side": "Folder.id",
            "foreign_keys": "Folder.parent_id",
        }
    )
    
    children: List["Folder"] = Relationship(
        back_populates="parent",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"}
    )
    
    videos: List["Video"] = Relationship(back_populates="folder")

class FolderPublic(FolderBase):
    id: int
    user_id: int
    parent_id: int | None
    video_count: int = 0
    children: List["FolderPublic"] = []

class FoldersPublic(SQLModel):
    data: list[FolderPublic]
    count: int

# =============================================================================
# Project Models
# =============================================================================
class ProjectBase(SQLModel):
    name: str = Field(max_length=255, description="Name of the project")
    ratio: ProjectRatio | None = Field(default=ProjectRatio.RATIO_16_9, description="Ratio of the project")
    resolution: str | None = Field(default=None, description="Resolution of the project")
    fps: float | None = Field(default=None, description="Frames per second of the project")
    last_opened: datetime | None = Field(default=None)
    mode: ProjectMode = Field(default=ProjectMode.PRIVATE, description="Project visibility mode")
    edits: Dict[str, Any] | None = Field(default=None, description="Project edit data stored as JSON", sa_column=Column(JSON))

class ProjectCreate(ProjectBase):
    video_ids: List[int] | None = Field(default=None, description="Optional list of video IDs to add to project")

class ProjectUpdate(SQLModel):
    name: str | None = Field(default=None, max_length=255)
    ratio: ProjectRatio | None = Field(default=None, description="Ratio of the project")
    resolution: str | None = Field(default=None)
    fps: float | None = Field(default=None)
    last_opened: datetime | None = Field(default=None)
    mode: ProjectMode | None = Field(default=None, description="Project visibility mode")
    edits: Dict[str, Any] | None = Field(default=None, description="Project edit data stored as JSON")
    

class ProjectVideoAssociation(SQLModel, table=True):
    project_id: str = Field(foreign_key="project.id", primary_key=True)
    video_id: int = Field(foreign_key="video.id", primary_key=True)
    
class ProjectAudioAssociation(SQLModel, table=True):
    project_id: str = Field(foreign_key="project.id", primary_key=True)
    audio_id: str = Field(foreign_key="audio.id", primary_key=True)

class Project(ProjectBase, table=True):
    id: str = Field(
        default_factory=lambda: f"P{uuid4().hex[:8]}", 
        primary_key=True
    )
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="projects")
    videos: List["Video"] = Relationship(back_populates="projects", link_model=ProjectVideoAssociation)
    audio: List["Audio"] = Relationship(back_populates="projects", link_model=ProjectAudioAssociation)
    export: List["Export"] = Relationship(back_populates="project")
    comments: List["Comment"] = Relationship(back_populates="project")
    published_exports: List["PublishedExport"] = Relationship(back_populates="project")

class ProjectPublic(ProjectBase):
    id: str
    user_id: int
    video_ids: List[int] = []

# =============================================================================
# Video Models
# =============================================================================

class VideoProcessingProgress(SQLModel):
    video: int = 0
    data: Dict[str, int] = Field(
        default_factory=lambda: {"tracking": 0, "detection": 0, "post_processing": 0}
    )
    mask: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "video": self.video,
            "data": self.data,
            "mask": self.mask,
        }

class VideoTagAssociation(SQLModel, table=True):
    video_id: int = Field(foreign_key="video.id", primary_key=True)
    tag_id: int = Field(foreign_key="tag.id", primary_key=True)

class Tag(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(max_length=50, unique=True, index=True)
    videos: List["Video"] = Relationship(back_populates="tags", link_model=VideoTagAssociation)

class VideoBase(ItemBase):
    game_id: str | None = Field(default=None, min_length=1, max_length=255)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    video_name_extension: str | None = Field(default='mp4', min_length=1, max_length=255)
    video_start_frame: int | None = Field(default=None)
    video_max_frame: int | None = Field(default=None)
    video_fps: float | None = Field(default=None)
    video_duration: float | None = Field(default=None)
    video_width: int | None = Field(default=None)
    video_height: int | None = Field(default=None)
    video_player_meta: List[Dict[str, Any]] | None = Field(
        default_factory=list, sa_column=Column(JSON)
    )
    video_data_to_load: List[Dict[str, Any]] = Field(
        default_factory=lambda: [
            {"type": "video", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "data", "required": False, "status": ProcessingStatus.PENDING.value},
            {"type": "mask", "required": False, "status": ProcessingStatus.PENDING.value},
            {"type": "sprites", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "webvtt", "required": True, "status": ProcessingStatus.PENDING.value},
            {"type": "thumbnail", "required": False, "status": ProcessingStatus.PENDING.value}
        ],
        sa_column=Column(JSON)
    )
    video_upload_dt: datetime | None = Field(default=None)
    video_processing_dt: datetime | None = Field(default=None)
    video_upload_comp_dt: datetime | None = Field(default=None)
    video_length_in_frames: int | None = Field(default=None)
    video_processing_progress: Dict[str, Any] = Field(
        default_factory=lambda: VideoProcessingProgress().to_dict(),
        sa_column=Column(JSON)
    )
    video_processing_status: Dict[str, str] | None = Field(
        default=None,
        sa_column=Column(JSON)
    )
    sport_type: SportType | None = Field(default=None, description="Sport category")
    video_type: VideoType = Field(default=VideoType.SOURCE, description="Type of video: source or clip")
    pipeline_type: PipelineType = Field(default=PipelineType.STANDARD, description="Processing pipeline: standard or auto_clip")
    is_public: bool = Field(default=False)
    upload_group_id: str | None = Field(default=None, max_length=50, index=True, description="Group ID for batch uploads - used to track completion of multi-file uploads")

class VideoCreate(VideoBase):
    project_id: str | None = Field(default=None)
    folder_id: int | None = Field(default=None, description="Folder to place video in")
    parent_video_id: int | None = Field(default=None, description="Parent video if this is a clip")
    tags: List[str] | None = Field(default=None)

class VideoUpdate(VideoBase):
    folder_id: int | None = Field(default=None, description="Folder to move video to")
    parent_video_id: int | None = Field(default=None, description="Parent video if this is a clip")
    tags: List[str] | None = Field(default=None)

class Video(VideoBase, table=True):
    __tablename__ = "video"
    __table_args__ = (
        Index("ix_video_folder_id_id", "folder_id", "id"),
    )
    
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=True)
    folder_id: int | None = Field(default=None, foreign_key="folder.id", nullable=True)
    parent_video_id: int | None = Field(default=None, foreign_key="video.id", nullable=True)
    
    # Relationships
    user: User | None = Relationship(back_populates="videos")
    folder: Optional["Folder"] = Relationship(back_populates="videos")
    projects: List[Project] = Relationship(back_populates="videos", link_model=ProjectVideoAssociation)
    tags: List[Tag] | None = Relationship(back_populates="videos", link_model=VideoTagAssociation)
    
    # Self-referential for clips derived from source videos
    parent_video: Optional["Video"] = Relationship(
        back_populates="children",
        sa_relationship_kwargs={
            "remote_side": "Video.id",
            "foreign_keys": "Video.parent_video_id",
        }
    )
    children: List["Video"] = Relationship(back_populates="parent_video")
    

class VideoPublic(VideoBase):
    id: int
    user_id: int | None
    tag_names: List[str]

class VideosPublic(SQLModel):
    data: list[VideoPublic]
    count: int
    
# =============================================================================
# Audio Models
# =============================================================================   

class AudioBase(SQLModel):
    audio_title: str = Field(max_length=255, description="Title of the audio")
    audio_type: str = Field(max_length=255, description="Type of the audio")
    audio_duration: float = Field(description="Duration of the audio")
    audio_upload_dt: datetime | None = Field(default=None)
    is_public: bool = Field(default=False)

class AudioCreate(AudioBase):
    pass

class AudioUpdate(AudioBase):
    pass

class Audio(AudioBase, table=True):
    id: str = Field(
        default_factory=lambda: f"aud_{uuid4().hex[:8]}", 
        primary_key=True
    )
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=True)
    user: User | None = Relationship(back_populates="audio")
    projects: List[Project] = Relationship(back_populates="audio", link_model=ProjectAudioAssociation)  


class AudioPublic(AudioBase):
    id: str

class AudiosPublic(SQLModel):
    data: list[AudioPublic]
    count: int

    
# =============================================================================
# Feedback and Support Models
# =============================================================================
class FeedbackBase(SQLModel):
    user_feedback: str = Field(max_length=255, description="Feedback")
    feedback_dt: datetime | None = Field(default_factory=datetime.now)
    ease_of_use_score: int | None = Field(default=None)
    feature: str | None = Field(default=None)
    feature_score: int | None = Field(default=None)
    overall_score: int | None = Field(default=None)

class FeedbackCreate(FeedbackBase):
    pass

class FeedbackUpdate(SQLModel):
    user_feedback: str | None = Field(default=None, max_length=255)
    feedback_dt: datetime | None = Field(default_factory=datetime.now)
    ease_of_use_score: int | None = Field(default=None)
    feature: str | None = Field(default=None)
    feature_score: int | None = Field(default=None)
    overall_score: int | None = Field(default=None)

class Feedback(FeedbackBase, table=True):
    feedback_id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="feedback")

class SupportBase(SQLModel):
    ticket_creation_time: datetime | None = Field(default_factory=datetime.now)
    ticket_title: str = Field(max_length=255)
    ticket_description: str = Field(max_length=255)
    first_response_time: datetime | None = Field(None)
    ticket_resolution_time: datetime | None = Field(None)
    satisfaction_score: int | None = Field(default=None)
    game_id: str | None = Field(default=None, max_length=255)

class SupportCreate(SupportBase):
    pass

class SupportUpdate(SQLModel):
    first_response_time: datetime | None = Field(None)
    ticket_resolution_time: datetime | None = Field(None)
    satisfaction_score: int | None = Field(default=None)

class Support(SupportBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="support")

# =============================================================================
# Session and Export Models
# =============================================================================
class SessionBase(SQLModel):
    session_start_dt: datetime | None = Field(default=None)
    session_end_dt: datetime | None = Field(default=None)

class SessionCreate(SessionBase):
    pass

class SessionUpdate(SessionBase):
    session_end_dt: datetime | None = Field(default=None)

class Session(SessionBase, table=True):
    session_id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="session")

class SessionPublic(SessionBase):
    session_id: int
    user_id: int

class ExportBase(SQLModel):
    export_dt: datetime | None = Field(None)
    export_comp_dt: datetime | None = Field(None)
    export_status: str = Field(max_length=255)
    game_id: str = Field(max_length=255, default=None)

class ExportCreate(ExportBase):
    project_id: str = Field(default=None)

class ExportUpdate(ExportBase):
    export_comp_dt: datetime | None = Field(default=None)
    export_status: str | None = Field(default=None, max_length=255)

class Export(ExportBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="export")
    project_id: str | None = Field(default=None, foreign_key="project.id")
    project: Project | None = Relationship(back_populates="export")

class ExportPublic(ExportBase):
    id: int
    user_id: int
    project_id: str | None = None
    game_id: str

# =============================================================================
# Survey Models
# =============================================================================
class SurveyBase(SQLModel):
    role_in_sports: str = Field(max_length=1000, description="What's your role(s) in sports?")
    which_sports: str = Field(max_length=1000, description="Which sport are you interested in?")
    prompt_to_try: str = Field(max_length=1000, description="What prompted you to try the Athleo.ai?")
    mattered_feature: str | None = Field(default=None, max_length=1000, description="What features mattered most to you?")
    social_media_platforms: str | None = Field(default=None, max_length=1000, description="If yes, which platforms will you use?")  
    how_heard_about: str = Field(max_length=1000, description="How did you first hear about Athleo.ai?")

class SurveyCreate(SurveyBase):
    pass

class SurveyUpdate(SQLModel):
    role_in_sports: str | None = Field(default=None, max_length=1000, description="What's your role in sports?")
    which_sports: str | None = Field(default=None, max_length=1000, description="Which sport are you interested in?")    
    prompt_to_try: str | None = Field(default=None, max_length=1000, description="What prompted you to try the Athleo.ai?")
    mattered_feature: str | None = Field(default=None, max_length=1000, description="What features mattered most to you?")
    social_media_platforms: str | None = Field(default=None, max_length=1000, description="If yes, which platforms will you use?")
    how_heard_about: str | None = Field(default=None, max_length=1000, description="How did you first hear about Athleo.ai?")

class Survey(SurveyBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=False)
    user: User | None = Relationship(back_populates="survey")

class SurveyPublic(SurveyBase):
    id: int
    user_id: int

class UploadBase(SQLModel):
    project_id: str | None = Field(default=None)
    tier: int = Field(default=0)
    sports_type: str = Field(default='basketball')
    debug: int = Field(default=1)
    video_trim_start: float = Field(default=-1.0)
    video_trim_end: float = Field(default=-1.0)
    url: Optional[str] = Field(default=None)
    target_user_email: Optional[str] = Field(default=None)

class UploadPublic(SQLModel):
    data: List[Any]
    status: str

class ProgressPublic(SQLModel):
    data: Dict[str, Any]
    status: str

# =============================================================================
# Comment Models
# =============================================================================
class CommentBase(SQLModel):
    text: str = Field(max_length=1000, description="Comment text")
    timestamp: int | None = Field(default=None, description="Frame number where comment is pinned (optional)")
    author_name: str = Field(max_length=255, description="Name of comment author")
    author_avatar: str | None = Field(default=None, max_length=500, description="Avatar URL")
    created_at: datetime = Field(default_factory=datetime.now)

class CommentCreate(CommentBase):
    project_id: str = Field(description="Project ID this comment belongs to")

class CommentUpdate(SQLModel):
    text: str | None = Field(default=None, max_length=1000)
    timestamp: int | None = Field(default=None, description="Frame number where comment is pinned (optional)")

class Comment(CommentBase, table=True):
    id: str = Field(
        default_factory=lambda: f"C{uuid4().hex[:8]}", 
        primary_key=True
    )
    project_id: str = Field(foreign_key="project.id", nullable=False)
    
    # Relationship
    project: Project | None = Relationship(back_populates="comments")

class CommentPublic(CommentBase):
    id: str
    project_id: str

class CommentsPublic(SQLModel):
    data: list[CommentPublic]
    count: int

# =============================================================================
# Published Export Models
# =============================================================================
class PublishedExportBase(SQLModel):
    video_filename: str = Field(max_length=255, description="Original video filename")
    created_at: datetime | None = Field(default_factory=datetime.now, nullable=True)
    tags: str | None = Field(default=None, max_length=255, description="Tags for the published export")
    description: str | None = Field(default=None, max_length=1000, description="Description of the published export")

class PublishedExportCreate(PublishedExportBase):
    id: str = Field(default_factory=lambda: f"{datetime.now().strftime('%m%d%y')}-{uuid4()}", primary_key=True)
    project_id: str = Field(description="Project ID to share")
    

class PublishedExportGenerateLink(SQLModel):
    project_id: str = Field(description="Project ID to share")
    tags: str | None = Field(default=None, max_length=255, description="Tags for the published export")
    description: str | None = Field(default=None, max_length=1000, description="Description of the published export")


class PublishedExportUpdate(SQLModel):
    video_filename: str | None = Field(default=None, max_length=255)
    tags: str | None = Field(default=None, max_length=255, description="Tags for the published export")
    description: str | None = Field(default=None, max_length=1000, description="Description of the published export")

class PublishedExport(PublishedExportBase, table=True):
    id: str | None = Field(default=None, primary_key=True)
    project_id: str = Field(foreign_key="project.id", nullable=False)
    user_id: int | None = Field(default=None, foreign_key="user.id", nullable=True)
    user: User | None = Relationship(back_populates="published_exports")
    project: Project | None = Relationship(back_populates="published_exports")

class PublishedExportPublic(PublishedExportBase):
    id: str
    project_id: str
    user_id: int | None

class PublishedExportsPublic(SQLModel):
    data: list[PublishedExportPublic]
    count: int


# =============================================================================
# Product Models
# =============================================================================
class ProductBase(SQLModel):
    stripe_product_id: str | None = Field(default=None, max_length=255, description="Stripe product ID")
    stripe_price_id: str | None = Field(default=None, max_length=255, unique=True, description="Stripe price ID")
    name: str = Field(max_length=255, unique=True, description="Product name")
    price_per_billing: float | None = Field(default=None, description="Price per billing cycle")
    billing_frequency: str | None = Field(default=None, max_length=50, description="Billing frequency (monthly, yearly, etc.)")
    features: Dict[str, Any] | None = Field(default=None, sa_column=Column(JSON), description="Product features and limits")
    date_deleted: datetime | None = Field(default=None, description="Soft delete timestamp")

class ProductCreate(ProductBase):
    pass

class ProductUpdate(SQLModel):
    stripe_product_id: str | None = Field(default=None, max_length=255)
    stripe_price_id: str | None = Field(default=None, max_length=255, unique=True)
    name: str | None = Field(default=None, max_length=255, unique=True)
    price_per_billing: float | None = Field(default=None)
    billing_frequency: str | None = Field(default=None, max_length=50)
    features: Dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))

class Product(ProductBase, table=True):
    id: UUID | None = Field(default=None, primary_key=True, description="UUID primary key")

class ProductPublic(ProductBase):
    id: UUID

class ProductsPublic(SQLModel):
    data: list[ProductPublic]
    count: int

# =============================================================================
# Product Interest Models
# =============================================================================
class ProductInterestBase(SQLModel):
    user_id: int = Field(foreign_key="user.id", description="User who showed interest")
    product_id: UUID = Field(foreign_key="product.id", description="Product of interest")
    interested_at: datetime = Field(default_factory=datetime.now, description="When interest was recorded")

class ProductInterestCreate(SQLModel):
    product_id: UUID = Field(description="Product ID user is interested in")
    cancel_url: str = Field(max_length=500, description="URL to redirect on cancel")
    success_url: str = Field(max_length=500, description="URL to redirect on success")

class ProductInterest(ProductInterestBase, table=True):
    __tablename__ = "product_interest"
    id: UUID | None = Field(default=None, primary_key=True, sa_column_kwargs={"server_default": text("gen_random_uuid()")}, description="UUID primary key")

class ProductInterestPublic(ProductInterestBase):
    id: UUID

# =============================================================================
# Invoice Models
# =============================================================================
class InvoiceBase(SQLModel):
    stripe_invoice_id: str | None = Field(default=None, unique=True, index=True, max_length=255)
    stripe_payment_intent_id: str | None = Field(default=None, unique=True, index=True, max_length=255)
    status: InvoiceStatus = Field(default=InvoiceStatus.UNPAID)
    subtotal: float = Field(description="Subtotal amount before taxes")
    tax_amount: float = Field(default=0.0, description="Tax amount")
    total_amount: float = Field(description="Total amount including tax")
    currency: str = Field(default="usd", max_length=3)
    created_at: datetime = Field(default_factory=datetime.now)
    paid_at: datetime | None = Field(default=None)
    due_date: datetime | None = Field(default=None)
    notes: str | None = Field(default=None, max_length=1000)

class InvoiceItemCreate(SQLModel):
    product_id: UUID | None = Field(default=None)
    description: str = Field(max_length=255, description="Description of the item")
    quantity: int = Field(default=1, description="Quantity of the item")
    unit_price: float = Field(description="Price per unit")

class InvoiceCreate(SQLModel):
    tax_amount: float = Field(default=0.0)
    currency: str = Field(default="usd", max_length=3)
    due_date: datetime | None = Field(default=None)
    notes: str | None = Field(default=None, max_length=1000)
    invoice_items: List[InvoiceItemCreate] = Field(description="Items included in this invoice")

class InvoiceUpdate(SQLModel):
    status: InvoiceStatus | None = Field(default=None)
    stripe_invoice_id: str | None = Field(default=None)
    stripe_payment_intent_id: str | None = Field(default=None)
    paid_at: datetime | None = Field(default=None)
    notes: str | None = Field(default=None, max_length=1000)

class Invoice(InvoiceBase, table=True):
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: int = Field(foreign_key="user.id", nullable=False)

    # Relationships
    user: "User" = Relationship(back_populates="invoices")
    invoice_items: List["InvoiceItem"] = Relationship(
        back_populates="invoice",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"}
    )

class InvoiceItemBase(SQLModel):
    product_id: UUID | None = Field(default=None, foreign_key="product.id")
    description: str = Field(max_length=255, description="Description of the item")
    quantity: int = Field(default=1, description="Quantity of the item")
    unit_price: float = Field(description="Price per unit")
    total_price: float = Field(description="Total price for this line item")

class InvoiceItem(InvoiceItemBase, table=True):
    __tablename__ = "invoice_item"
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    invoice_id: UUID = Field(foreign_key="invoice.id", nullable=False)

    # Relationships
    invoice: Invoice = Relationship(back_populates="invoice_items")
    product: Optional["Product"] = Relationship()

class InvoiceItemPublic(InvoiceItemBase):
    id: UUID
    invoice_id: UUID
    product_name: str | None = None

class InvoicePublic(InvoiceBase):
    id: UUID
    user_id: int
    invoice_items: List[InvoiceItemPublic] = []

class InvoicesPublic(SQLModel):
    data: List[InvoicePublic]
    count: int

# =============================================================================
# User Product History Models (Subscription Change Tracking)
# =============================================================================
class UserProductHistoryBase(SQLModel):
    user_id: int = Field(foreign_key="user.id", description="User who changed subscription")
    from_product_id: UUID | None = Field(default=None, foreign_key="product.id", description="Previous product (null for new subscriptions)")
    to_product_id: UUID | None = Field(default=None, foreign_key="product.id", description="New product (null for cancellations)")
    change_type: SubscriptionChangeType = Field(description="Type of subscription change")
    changed_at: datetime = Field(default_factory=datetime.now, description="When the change occurred")
    stripe_subscription_id: str | None = Field(default=None, max_length=255, description="Stripe subscription ID")
    invoice_id: UUID | None = Field(default=None, foreign_key="invoice.id", description="Associated invoice if any")
    notes: str | None = Field(default=None, max_length=500, description="Additional notes about the change")

class UserProductHistory(UserProductHistoryBase, table=True):
    __tablename__ = "user_product_history"
    id: UUID = Field(default_factory=uuid4, primary_key=True)

class UserProductHistoryPublic(UserProductHistoryBase):
    id: UUID

class UserProductHistoriesPublic(SQLModel):
    data: List[UserProductHistoryPublic]
    count: int
