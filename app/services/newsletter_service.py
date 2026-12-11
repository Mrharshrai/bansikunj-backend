"""Newsletter subscription business logic.

Public callers can subscribe and unsubscribe by email. Admin callers can list,
update and delete subscriptions. Duplicate subscriptions by email are
impossible because ``email`` is unique and re-subscribing re-activates the
existing row instead of creating a second one.

No emails are actually sent here: this module only persists the subscription
decision. Sending a welcome/confirmation message is the email transport's job
(Phase 7 email plumbing) and is deliberately kept out of this service so the
subscription record is written whether or not a mail provider is configured.
"""
from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, NotFoundError
from ..core.logging import get_logger
from ..models.newsletter import NewsletterSource
from ..repositories.newsletter_repository import NewsletterFilter, NewsletterRepository

logger = get_logger(__name__)


class NewsletterService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.subscriptions = NewsletterRepository(session)

    # -------------------------------------------------------------------- read
    async def list(
        self,
        *,
        filters: NewsletterFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list, int]:
        return await self.subscriptions.list(
            filters=filters, limit=limit, offset=offset
        )

    async def get(self, subscription_id: uuid.UUID):
        subscription = await self.subscriptions.get_by_id(subscription_id)
        if subscription is None:
            raise NotFoundError(
                "Newsletter subscription not found",
                error_code="newsletter_subscription_not_found",
            )
        return subscription

    # ------------------------------------------------------------------ write
    async def subscribe(
        self,
        *,
        email: str,
        name: str | None = None,
        source: NewsletterSource = NewsletterSource.WEBSITE,
    ):
        """Subscribe an email, re-activating an unsubscribed row if needed."""
        subscription = await self.subscriptions.subscribe(
            email=email, name=name, source=source
        )
        logger.info(
            "newsletter.subscribed",
            email=subscription.email,
            source=subscription.source.value,
            is_subscribed=subscription.is_subscribed,
        )
        return subscription

    async def unsubscribe(self, email: str):
        """Unsubscribe an email. Returns ``None`` when not subscribed."""
        subscription = await self.subscriptions.unsubscribe(email)
        if subscription is None:
            raise NotFoundError(
                "No active subscription for this email",
                error_code="newsletter_subscription_not_found",
            )
        logger.info("newsletter.unsubscribed", email=subscription.email)
        return subscription

    async def update(
        self, subscription_id: uuid.UUID, **values: object
    ):
        subscription = await self.get(subscription_id)
        subscription = await self.subscriptions.update(subscription, **values)
        return subscription

    async def delete(self, subscription_id: uuid.UUID) -> None:
        subscription = await self.get(subscription_id)
        await self.subscriptions.delete(subscription)
        logger.info(
            "newsletter.deleted",
            subscription_id=str(subscription_id),
            email=subscription.email,
        )


__all__ = ["NewsletterService"]
