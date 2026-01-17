from datetime import timedelta
from typing import Any, List
from uuid import UUID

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
    Product,
    UserProductUpgrade,
    UserProductUpgradeResponse,
    UserProductHistory,
    SubscriptionChangeType,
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

    # Get the most recent product interest for this user (fake door)
    product_interest_statement = (
        select(ProductInterest)
        .where(ProductInterest.user_id == current_user.id)
        .order_by(ProductInterest.interested_at.desc())
        .limit(1)
    )
    most_recent_interest = session.exec(product_interest_statement).first()
    user_dict["interested_product_id"] = most_recent_interest.product_id if most_recent_interest else None

    # Get product name for actual subscription
    if current_user.product_id:
        product = session.get(Product, current_user.product_id)
        user_dict["product_name"] = product.name if product else None
    else:
        user_dict["product_name"] = None

    # Check if user has ever had a trial (any CONVERSION record means they used their trial)
    conversion_record = session.exec(
        select(UserProductHistory)
        .where(UserProductHistory.user_id == current_user.id)
        .where(UserProductHistory.change_type == SubscriptionChangeType.CONVERSION)
        .limit(1)
    ).first()
    user_dict["has_used_trial"] = conversion_record is not None

    # Check if subscription is pending cancellation (cancel_at_period_end)
    user_dict["subscription_status"] = None
    if current_user.stripe_customer_id and settings.stripe_enabled:
        try:
            import stripe
            import logging
            from datetime import datetime
            stripe.api_key = settings.STRIPE_SECRET_KEY
            subscriptions = stripe.Subscription.list(
                customer=current_user.stripe_customer_id,
                status="active",
                limit=1,
            )
            if subscriptions.data:
                sub = subscriptions.data[0]
                logging.info(f"Subscription {sub.id}: cancel_at_period_end={sub.cancel_at_period_end}, cancel_at={sub.cancel_at}")
                # Check for scheduled cancellation - either via cancel_at_period_end OR direct cancel_at
                # Stripe Portal sets cancel_at directly without cancel_at_period_end
                if sub.cancel_at or sub.cancel_at_period_end:
                    # Use cancel_at if available, otherwise use current_period_end from subscription
                    if sub.cancel_at:
                        ends_at = datetime.fromtimestamp(sub.cancel_at)
                    else:
                        # Fallback: use current_period_end from subscription
                        ends_at = datetime.fromtimestamp(sub.current_period_end)
                    
                    # Check if this is an explicit downgrade to free (from our UI) vs pure cancellation (from Stripe portal)
                    metadata = sub.metadata or {}
                    action = SubscriptionChangeType.DOWNGRADE if metadata.get("cancelled_reason") == "downgrade_to_free" else SubscriptionChangeType.CANCELLATION
                    
                    # Get the current product being cancelled from subscription
                    current_product_info = None
                    sub_items = sub.get("items", {}).get("data", [])
                    if sub_items:
                        price_id = sub_items[0].get("price", {}).get("id")
                        if price_id:
                            current_sub_product = session.exec(
                                select(Product).where(Product.stripe_price_id == price_id)
                            ).first()
                            if current_sub_product:
                                current_product_info = {
                                    "id": str(current_sub_product.id),
                                    "name": current_sub_product.name,
                                }
                    
                    # Get the target product (for downgrade to free)
                    target_product_info = None
                    new_product_id = metadata.get("new_product_id")
                    if new_product_id:
                        try:
                            target_product = session.get(Product, UUID(new_product_id))
                            if target_product:
                                target_product_info = {
                                    "id": str(target_product.id),
                                    "name": target_product.name,
                                }
                        except (ValueError, TypeError):
                            pass
                    
                    user_dict["subscription_status"] = {
                        "action": action,
                        "ends_at": ends_at,
                        "current_product": current_product_info,
                        "target_product": target_product_info,
                    }
                    logging.info(f"Set subscription_status: action={action}, ends_at={ends_at}, current_product={current_product_info}, target_product={target_product_info}")
        except Exception as e:
            import logging
            logging.error(f"Error checking subscription status: {e}")
            pass  # Silently fail - don't break /me endpoint for Stripe issues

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


@router.patch("/me/upgrade", response_model=UserProductUpgradeResponse)
def upgrade_product(
    session: SessionDep,
    current_user: CurrentUser,
    upgrade_request: UserProductUpgrade,
) -> Any:
    """
    Upgrade/downgrade user's subscription to a new product.

    After successful payment, the Stripe webhook handler updates user.product_id
    """
    import stripe
    import logging

    # Verify product exists
    product = session.get(Product, upgrade_request.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    # Check if Stripe is configured
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe is not configured")

    stripe.api_key = settings.STRIPE_SECRET_KEY

    # Check if product has limited spots (e.g., Early Bird Lifetime)
    if product.features and product.features.get("max_spots"):
        max_spots = product.features["max_spots"]
        current_count = session.exec(
            select(func.count()).select_from(User).where(User.product_id == product.id)
        ).one()
        if current_count >= max_spots:
            raise HTTPException(
                status_code=400,
                detail=f"Sorry, this offer is sold out. All {max_spots} spots have been claimed."
            )

    # Create or retrieve Stripe customer
    if not current_user.stripe_customer_id:
        customer = stripe.Customer.create(
            email=current_user.email,
            name=current_user.full_name or current_user.email,
            metadata={"user_id": str(current_user.id)},
        )
        current_user.stripe_customer_id = customer.id
        session.add(current_user)
        session.commit()
        session.refresh(current_user)

    # Determine if target is free plan (no price or price <= 0)
    is_free_plan = not product.stripe_price_id or not product.price_per_billing or product.price_per_billing <= 0
    is_one_time = product.billing_frequency in ("lifetime", "one_time")

    stripe_checkout_url = None
    message = ""

    # Check for existing active subscriptions
    existing_subscriptions = stripe.Subscription.list(
        customer=current_user.stripe_customer_id,
        status="active",
        limit=10,
    )

    if existing_subscriptions.data:
        existing_subscription = existing_subscriptions.data[0]
        logging.info(f"Found existing subscription {existing_subscription.id} for user {current_user.id}")

        if is_free_plan:
            # PAID -> FREE: Cancel subscription at end of billing period
            stripe.Subscription.modify(
                existing_subscription.id,
                cancel_at_period_end=True,
                metadata={
                    "cancelled_reason": "downgrade_to_free",
                    "cancelled_by_user": str(current_user.id),
                    "new_product_id": str(product.id),
                },
            )
            logging.info(f"Scheduled subscription {existing_subscription.id} for cancellation at period end")

            # Record the change
            history = UserProductHistory(
                user_id=current_user.id,
                from_product_id=current_user.product_id,
                to_product_id=product.id,
                change_type=SubscriptionChangeType.DOWNGRADE,
                stripe_subscription_id=existing_subscription.id,
                notes="Downgrade to free plan - cancels at end of billing period",
            )
            session.add(history)

            message = f"Your subscription will be cancelled at the end of your billing period. You'll be switched to {product.name} then."

        elif is_one_time:
            # PAID SUBSCRIPTION -> LIFETIME: Need checkout for one-time payment
            # Don't cancel subscription here - wait until payment succeeds in webhook
            # This prevents leaving users in a bad state if they abandon checkout

            # Create checkout for lifetime
            checkout_session = stripe.checkout.Session.create(
                customer=current_user.stripe_customer_id,
                line_items=[{"price": product.stripe_price_id, "quantity": 1}],
                mode="payment",
                success_url=upgrade_request.success_url,
                cancel_url=upgrade_request.cancel_url,
                metadata={
                    "user_id": str(current_user.id),
                    "product_id": str(upgrade_request.product_id),
                    "is_lifetime_upgrade": "true",
                },
            )
            stripe_checkout_url = checkout_session.url
            message = f"Redirecting to checkout for {product.name}."

        else:
            # PAID -> PAID: Update subscription with proration
            updated_subscription = stripe.Subscription.modify(
                existing_subscription.id,
                items=[{
                    "id": existing_subscription["items"]["data"][0].id,
                    "price": product.stripe_price_id,
                }],
                cancel_at_period_end=False,  # Clear any pending cancellation
                proration_behavior="create_prorations",
                metadata={
                    "user_id": str(current_user.id),
                    "product_id": str(product.id),
                    "billing_frequency": product.billing_frequency,
                },
            )
            logging.info(f"Updated subscription {updated_subscription.id} to {product.name}")

            # Update user's product immediately
            old_product_id = current_user.product_id
            current_user.product_id = product.id
            session.add(current_user)

            # Record the change
            change_type = SubscriptionChangeType.UPGRADE  # Could detect downgrade by comparing prices
            history = UserProductHistory(
                user_id=current_user.id,
                from_product_id=old_product_id,
                to_product_id=product.id,
                change_type=change_type,
                stripe_subscription_id=updated_subscription.id,
                notes=f"Subscription updated to {product.name} with proration",
            )
            session.add(history)

            message = f"Your subscription has been updated to {product.name}. Proration will be applied to your next invoice."

    else:
        # No existing subscription
        if is_free_plan:
            # NO SUB -> FREE: Just update user to free plan
            old_product_id = current_user.product_id
            current_user.product_id = product.id
            session.add(current_user)

            if old_product_id:
                history = UserProductHistory(
                    user_id=current_user.id,
                    from_product_id=old_product_id,
                    to_product_id=product.id,
                    change_type=SubscriptionChangeType.DOWNGRADE,
                    notes="Switched to free plan",
                )
                session.add(history)

            message = f"You are now on {product.name}."

        else:
            # NO SUB -> PAID: Create checkout session
            checkout_mode = "payment" if is_one_time else "subscription"
            checkout_params = {
                "customer": current_user.stripe_customer_id,
                "line_items": [{"price": product.stripe_price_id, "quantity": 1}],
                "mode": checkout_mode,
                "success_url": upgrade_request.success_url,
                "cancel_url": upgrade_request.cancel_url,
                "allow_promotion_codes": True,
                "metadata": {
                    "user_id": str(current_user.id),
                    "product_id": str(upgrade_request.product_id),
                },
            }
            # Add 7-day free trial for subscriptions only IF user hasn't used trial before
            if checkout_mode == "subscription":
                # Check if user has ever converted (used their trial)
                conversion_exists = session.exec(
                    select(UserProductHistory)
                    .where(UserProductHistory.user_id == current_user.id)
                    .where(UserProductHistory.change_type == SubscriptionChangeType.CONVERSION)
                    .limit(1)
                ).first()
                if not conversion_exists:
                    checkout_params["subscription_data"] = {"trial_period_days": 7}
            checkout_session = stripe.checkout.Session.create(**checkout_params)
            stripe_checkout_url = checkout_session.url
            message = f"Redirecting to checkout for {product.name}"

    session.commit()
    session.refresh(current_user)

    # Build user public response
    user_dict = current_user.model_dump()
    user_dict["is_survey_completed"] = current_user.survey is not None
    user_dict["interested_product_id"] = None  # Deprecated - no longer tracking
    user_dict["product_name"] = product.name if current_user.product_id == product.id else None
    # Check if user has used trial (CONVERSION record exists)
    conversion_check = session.exec(
        select(UserProductHistory)
        .where(UserProductHistory.user_id == current_user.id)
        .where(UserProductHistory.change_type == SubscriptionChangeType.CONVERSION)
        .limit(1)
    ).first()
    user_dict["has_used_trial"] = conversion_check is not None

    return UserProductUpgradeResponse(
        user=UserPublic(**user_dict),
        stripe_checkout_url=stripe_checkout_url,
        is_subscription_update=current_user.product_id is not None,
        message=message,
    )


@router.get("/me/billing-portal")
def get_billing_portal(
    current_user: CurrentUser,
    return_url: str = "https://creator.athleo.ai/settings",
) -> dict:
    """
    Generate a Stripe Customer Portal session URL.

    Allows customers to:
    - View invoice history
    - Update payment methods
    - Cancel subscriptions (configured in Stripe Dashboard)
    """
    import stripe

    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe is not configured")

    if not current_user.stripe_customer_id:
        raise HTTPException(
            status_code=400,
            detail="No billing account found. Please subscribe to a plan first."
        )

    stripe.api_key = settings.STRIPE_SECRET_KEY

    session = stripe.billing_portal.Session.create(
        customer=current_user.stripe_customer_id,
        return_url=return_url,
    )

    return {"url": session.url}