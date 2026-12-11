"""Newsletter endpoints.

Public routes let a visitor subscribe and unsubscribe by email. Admin routes
list, update and delete subscriptions. Duplicate subscriptions by email are
impossible because ``email`` is unique and re-subscribing re-activates the
existing row instead of creating a second one.

No emails are sent here: this module only persists the subscription decision.
Sending a welcome/confirmation message is the email transport's job.
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from ...core.dependencies import AdminContext, DbSessionDep, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.permissions import Permission
from ...repositories.newsletter_repository import NewsletterFilter
from ...schemas.newsletter import (
    NewsletterCreate,
    NewsletterOut,
    NewsletterPage,
    NewsletterSubscribeIn,
    NewsletterSubscribeOut,
    NewsletterUnsubscribeIn,
    NewsletterUpdate,
)
from ...services.newsletter_service import NewsletterService

router = APIRouter(prefix="/newsletter", tags=["newsletter"])
NewsletterReadDep = Annotated[
    AdminContext, Depends(admin_context(Permission.OFFERS_VIEW))
]
NewsletterWriteDep = Annotated[
    AdminContext, Depends(admin_context(Permission.OFFERS_MANAGE))
]


def get_newsletter_service(session: DbSessionDep) -> NewsletterService:
    return NewsletterService(session)


NewsletterServiceDep = Annotated[NewsletterService, Depends(get_newsletter_service)]


# ---------------------------------------------------------------- public
@router.post(
    "/subscribe",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[NewsletterSubscribeOut],
    summary="Subscribe to the newsletter",
)
async def subscribe(
    payload: NewsletterSubscribeIn,
    service: NewsletterServiceDep,
) -> SuccessEnvelope[NewsletterSubscribeOut]:
    """Subscribe an email to marketing news.

    Re-subscribing an unsubscribed email re-activates the existing row instead
    of creating a duplicate, so the unique constraint on ``email`` is never
    violated.
    """
    subscription = await service.subscribe(
        email=payload.email,
        name=payload.name,
        source=payload.source,
    )
    return SuccessEnvelope(
        message="Subscribed successfully",
        data=NewsletterSubscribeOut(
            email=subscription.email,
            is_subscribed=subscription.is_subscribed,
            source=subscription.source,
        ),
    )


@router.post(
    "/unsubscribe",
    response_model=SuccessEnvelope[NewsletterSubscribeOut],
    summary="Unsubscribe from the newsletter",
)
async def unsubscribe(
    payload: NewsletterUnsubscribeIn,
    service: NewsletterServiceDep,
) -> SuccessEnvelope[NewsletterSubscribeOut]:
    """Unsubscribe an email. A 404 is returned when the email is not subscribed."""
    subscription = await service.unsubscribe(email=payload.email)
    return SuccessEnvelope(
        message="Unsubscribed successfully",
        data=NewsletterSubscribeOut(
            email=subscription.email,
            is_subscribed=subscription.is_subscribed,
            source=subscription.source,
        ),
    )


# ------------------------------------------------------------------- admin
@router.get(
    "/admin",
    response_model=SuccessEnvelope[NewsletterPage],
    summary="List newsletter subscriptions (admin)",
)
async def list_subscriptions(
    service: NewsletterServiceDep,
    _: NewsletterReadDep,
    q: Annotated[str | None, Query(description="Match email or name.")] = None,
    is_subscribed: Annotated[
        bool | None,
        Query(description="Only subscribed or only unsubscribed."),
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[NewsletterPage]:
    subscriptions, total = await service.list(
        filters=NewsletterFilter(q=q, is_subscribed=is_subscribed),
        limit=limit,
        offset=(page - 1) * limit,
    )
    return SuccessEnvelope(
        message="Newsletter subscriptions retrieved successfully",
        data=NewsletterPage.build(
            [NewsletterOut.from_entity(s) for s in subscriptions],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.get(
    "/admin/{subscription_id}",
    response_model=SuccessEnvelope[NewsletterOut],
    summary="Get one subscription (admin)",
)
async def get_subscription(
    subscription_id: Annotated[uuid.UUID, Path(description="Subscription id")],
    service: NewsletterServiceDep,
    _: NewsletterReadDep,
) -> SuccessEnvelope[NewsletterOut]:
    subscription = await service.get(subscription_id)
    return SuccessEnvelope(
        message="Newsletter subscription retrieved successfully",
        data=NewsletterOut.from_entity(subscription),
    )


@router.patch(
    "/admin/{subscription_id}",
    response_model=SuccessEnvelope[NewsletterOut],
    summary="Update a subscription (admin)",
)
async def update_subscription(
    subscription_id: Annotated[uuid.UUID, Path(description="Subscription id")],
    payload: NewsletterUpdate,
    service: NewsletterServiceDep,
    _: NewsletterWriteDep,
) -> SuccessEnvelope[NewsletterOut]:
    changes: dict[str, object] = {}
    if payload.name is not None:
        changes["name"] = payload.name
    if payload.source is not None:
        changes["source"] = payload.source
    if payload.is_subscribed is not None:
        changes["is_subscribed"] = payload.is_subscribed

    subscription = await service.update(subscription_id, **changes)
    return SuccessEnvelope(
        message="Newsletter subscription updated successfully",
        data=NewsletterOut.from_entity(subscription),
    )


@router.delete(
    "/admin/{subscription_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a subscription (admin)",
)
async def delete_subscription(
    subscription_id: Annotated[uuid.UUID, Path(description="Subscription id")],
    service: NewsletterServiceDep,
    _: NewsletterWriteDep,
) -> SuccessEnvelope[None]:
    """Hard delete a subscription."""
    await service.delete(subscription_id)
    return SuccessEnvelope(
        message="Newsletter subscription deleted successfully", data=None
    )


__all__ = ["router"]
