"""
Stripe webhook handler for processing payment events.
"""
import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Header
from sqlmodel import select
import stripe

from app.api.deps import SessionDep
from app.core.config import settings
from app.models import (
    User,
    Product,
    Invoice,
    InvoiceItem,
    InvoiceStatus,
    UserProductHistory,
    SubscriptionChangeType,
    Message,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/webhook", response_model=Message)
async def stripe_webhook(
    request: Request,
    session: SessionDep,
    stripe_signature: str = Header(None, alias="Stripe-Signature"),
) -> Any:
    """
    Handle Stripe webhook events.

    Events handled:
    - checkout.session.completed: User completed checkout
    - invoice.payment_succeeded: Subscription payment successful
    - invoice.payment_failed: Subscription payment failed
    - customer.subscription.updated: Subscription changed
    - customer.subscription.deleted: Subscription cancelled
    """
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe is not configured")

    # Get raw body for signature verification
    payload = await request.body()

    # Verify webhook signature
    if not settings.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Stripe webhook secret not configured")

    if not stripe_signature:
        raise HTTPException(status_code=400, detail="Missing Stripe-Signature header")

    try:
        event = stripe.Webhook.construct_event(
            payload, stripe_signature, settings.STRIPE_WEBHOOK_SECRET
        )
    except ValueError as e:
        logger.error(f"Invalid payload: {e}")
        raise HTTPException(status_code=400, detail="Invalid payload")
    except stripe.error.SignatureVerificationError as e:
        logger.error(f"Invalid signature: {e}")
        raise HTTPException(status_code=400, detail="Invalid signature")

    event_type = event["type"]
    data = event["data"]["object"]

    logger.info(f"Received Stripe webhook: {event_type}")

    try:
        if event_type == "checkout.session.completed":
            await handle_checkout_completed(session, data)
        elif event_type == "invoice.payment_succeeded":
            await handle_invoice_payment_succeeded(session, data)
        elif event_type == "invoice.payment_failed":
            await handle_invoice_payment_failed(session, data)
        elif event_type == "customer.subscription.updated":
            await handle_subscription_updated(session, data)
        elif event_type == "customer.subscription.deleted":
            await handle_subscription_deleted(session, data)
        else:
            logger.info(f"Unhandled event type: {event_type}")
    except Exception as e:
        logger.error(f"Error handling webhook {event_type}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

    return Message(message=f"Webhook {event_type} processed successfully")


async def handle_checkout_completed(session: SessionDep, data: dict) -> None:
    """Handle checkout.session.completed event."""
    customer_id = data.get("customer")
    metadata = data.get("metadata", {})
    user_id = metadata.get("user_id")
    product_id = metadata.get("product_id")

    if not user_id:
        logger.warning("No user_id in checkout metadata")
        return

    # Find user
    user = session.get(User, int(user_id))
    if not user:
        logger.error(f"User {user_id} not found")
        return

    # Update user's stripe_customer_id if not set
    if not user.stripe_customer_id and customer_id:
        user.stripe_customer_id = customer_id

    # Update user's product_id if provided
    if product_id:
        old_product_id = user.product_id
        user.product_id = UUID(product_id)

        # Record subscription change
        change_type = SubscriptionChangeType.CONVERSION if not old_product_id else SubscriptionChangeType.UPGRADE
        history = UserProductHistory(
            user_id=user.id,
            from_product_id=old_product_id,
            to_product_id=UUID(product_id),
            change_type=change_type,
            stripe_subscription_id=data.get("subscription"),
            notes=f"Checkout completed via Stripe"
        )
        session.add(history)

    session.add(user)
    session.commit()
    logger.info(f"Checkout completed for user {user_id}")


async def handle_invoice_payment_succeeded(session: SessionDep, data: dict) -> None:
    """Handle invoice.payment_succeeded event."""
    stripe_invoice_id = data.get("id")
    customer_id = data.get("customer")
    amount_paid = data.get("amount_paid", 0) / 100  # Convert from cents
    currency = data.get("currency", "usd")

    # Find user by stripe_customer_id
    statement = select(User).where(User.stripe_customer_id == customer_id)
    user = session.exec(statement).first()

    if not user:
        logger.warning(f"No user found for customer {customer_id}")
        return

    # Check if invoice already exists
    statement = select(Invoice).where(Invoice.stripe_invoice_id == stripe_invoice_id)
    existing_invoice = session.exec(statement).first()

    if existing_invoice:
        # Update existing invoice
        existing_invoice.status = InvoiceStatus.PAID
        existing_invoice.paid_at = datetime.now()
        session.add(existing_invoice)
    else:
        # Create new invoice record
        invoice = Invoice(
            user_id=user.id,
            stripe_invoice_id=stripe_invoice_id,
            stripe_payment_intent_id=data.get("payment_intent"),
            status=InvoiceStatus.PAID,
            subtotal=amount_paid,
            tax_amount=0,
            total_amount=amount_paid,
            currency=currency,
            paid_at=datetime.now(),
        )
        session.add(invoice)

        # Add invoice items from line items
        for line_item in data.get("lines", {}).get("data", []):
            item = InvoiceItem(
                invoice_id=invoice.id,
                description=line_item.get("description", "Subscription"),
                quantity=line_item.get("quantity", 1),
                unit_price=line_item.get("amount", 0) / 100,
                total_price=line_item.get("amount", 0) / 100,
            )
            session.add(item)

    session.commit()
    logger.info(f"Invoice payment succeeded for user {user.id}")


async def handle_invoice_payment_failed(session: SessionDep, data: dict) -> None:
    """Handle invoice.payment_failed event."""
    stripe_invoice_id = data.get("id")
    customer_id = data.get("customer")

    # Find user by stripe_customer_id
    statement = select(User).where(User.stripe_customer_id == customer_id)
    user = session.exec(statement).first()

    if not user:
        logger.warning(f"No user found for customer {customer_id}")
        return

    # Update or create invoice with failed status
    statement = select(Invoice).where(Invoice.stripe_invoice_id == stripe_invoice_id)
    invoice = session.exec(statement).first()

    if invoice:
        invoice.status = InvoiceStatus.UNPAID
        invoice.notes = f"Payment failed: {data.get('last_finalization_error', {}).get('message', 'Unknown error')}"
        session.add(invoice)
        session.commit()

    logger.warning(f"Invoice payment failed for user {user.id}")


async def handle_subscription_updated(session: SessionDep, data: dict) -> None:
    """Handle customer.subscription.updated event."""
    customer_id = data.get("customer")
    subscription_id = data.get("id")
    status = data.get("status")

    # Find user by stripe_customer_id
    statement = select(User).where(User.stripe_customer_id == customer_id)
    user = session.exec(statement).first()

    if not user:
        logger.warning(f"No user found for customer {customer_id}")
        return

    # Get product from subscription items
    items = data.get("items", {}).get("data", [])
    if items:
        price_id = items[0].get("price", {}).get("id")
        if price_id:
            # Find product by stripe_price_id
            statement = select(Product).where(Product.stripe_price_id == price_id)
            product = session.exec(statement).first()

            if product and user.product_id != product.id:
                old_product_id = user.product_id
                user.product_id = product.id

                # Determine change type
                if not old_product_id:
                    change_type = SubscriptionChangeType.CONVERSION
                elif status == "active":
                    change_type = SubscriptionChangeType.UPGRADE  # Could also be downgrade
                else:
                    change_type = SubscriptionChangeType.UPGRADE

                history = UserProductHistory(
                    user_id=user.id,
                    from_product_id=old_product_id,
                    to_product_id=product.id,
                    change_type=change_type,
                    stripe_subscription_id=subscription_id,
                    notes=f"Subscription updated to {product.name}"
                )
                session.add(history)
                session.add(user)
                session.commit()

    logger.info(f"Subscription updated for user {user.id}")


async def handle_subscription_deleted(session: SessionDep, data: dict) -> None:
    """Handle customer.subscription.deleted event."""
    customer_id = data.get("customer")
    subscription_id = data.get("id")

    # Find user by stripe_customer_id
    statement = select(User).where(User.stripe_customer_id == customer_id)
    user = session.exec(statement).first()

    if not user:
        logger.warning(f"No user found for customer {customer_id}")
        return

    old_product_id = user.product_id
    user.product_id = None

    # Record cancellation
    history = UserProductHistory(
        user_id=user.id,
        from_product_id=old_product_id,
        to_product_id=None,
        change_type=SubscriptionChangeType.CANCELLATION,
        stripe_subscription_id=subscription_id,
        notes="Subscription cancelled"
    )
    session.add(history)
    session.add(user)
    session.commit()

    logger.info(f"Subscription cancelled for user {user.id}")