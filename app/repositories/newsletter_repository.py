"""Newsletter subscription persistence.

A subscription is owned by an email address. ``email`` is unique and normalised
to lowercase on write so that ``you@example.com`` and ``YOU@EXAMPLE.COM`` cannot
both subscribe. Unsubscribing flips ``is_subscribed`` to false rather than
deleting the row, so the opt-in audit trail is preserved.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.newsletter import NewsletterSubscription, NewsletterSource


@dataclass(frozen=True, slots=True)
class NewsletterFilter:
    """Everything that narrows a newsletter listing."""

    q: str | None = None
    is_subscribed: bool | None = None
    source: NewsletterSource | None = None


class NewsletterRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ create
    async def create(self, **values: object) -> NewsletterSubscription:
        subscription = NewsletterSubscription(**values)
        self.session.add(subscription)
        await self.session.flush()
        return subscription

    # -------------------------------------------------------------------- read
    async def get_by_id(self, subscription_id: uuid.UUID | str) -> NewsletterSubscription | None:
        result = await self.session.execute(
            select(NewsletterSubscription).where(
                NewsletterSubscription.id == self._as_uuid(subscription_id)
            )
        )
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> NewsletterSubscription | None:
        """Resolve a subscription by email, case-insensitively."""
        normalised = email.strip().lower()
        result = await self.session.execute(
            select(NewsletterSubscription).where(
                NewsletterSubscription.email == normalised
            )
        )
        return result.scalar_one_or_none()

    async def list(
        self,
        *,
        filters: NewsletterFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[NewsletterSubscription], int]:
        """Return one page of subscriptions plus the total number of matches."""
        filters = filters or NewsletterFilter()
        conditions = self._conditions(filters)

        total_result = await self.session.execute(
            select(func.count()).select_from(NewsletterSubscription).where(*conditions)
        )
        total = int(total_result.scalar_one())

        result = await self.session.execute(
            select(NewsletterSubscription)
            .where(*conditions)
            .order_by(NewsletterSubscription.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    # ------------------------------------------------------------------ write
    async def subscribe(
        self,
        *,
        email: str,
        name: str | None = None,
        source: NewsletterSource = NewsletterSource.WEBSITE,
    ) -> NewsletterSubscription:
        """Create a subscription, or re-activate an unsubscribed one.

        Re-subscribing an unsubscribed email flips ``is_subscribed`` back to
        true and clears ``unsubscribed_at`` instead of creating a duplicate row,
        so the unique constraint on ``email`` is never violated.
        """
        existing = await self.get_by_email(email)
        if existing is not None:
            existing.is_subscribed = True
            existing.unsubscribed_at = None
            existing.source = source
            if name is not None:
                existing.name = name
            await self.session.flush()
            return existing

        subscription = NewsletterSubscription(
            email=email.strip().lower(),
            name=name.strip() if name else None,
            source=source,
        )
        self.session.add(subscription)
        await self.session.flush()
        return subscription

    async def unsubscribe(self, email: str) -> NewsletterSubscription | None:
        """Flip ``is_subscribed`` to false and stamp ``unsubscribed_at``.

        Returns ``None`` when the email is not subscribed.
        """
        subscription = await self.get_by_email(email)
        if subscription is None or not subscription.is_subscribed:
            return None
        subscription.is_subscribed = False
        subscription.unsubscribed_at = datetime.now()
        await self.session.flush()
        return subscription

    async def update(
        self, subscription: NewsletterSubscription, **values: object
    ) -> NewsletterSubscription:
        for key, value in values.items():
            setattr(subscription, key, value)
        await self.session.flush()
        return subscription

    async def delete(self, subscription: NewsletterSubscription) -> None:
        await self.session.delete(subscription)
        await self.session.flush()

    # --------------------------------------------------------------- internal
    def _conditions(self, filters: NewsletterFilter) -> list:
        conditions: list = []
        if filters.q:
            pattern = f"%{filters.q.strip()}%"
            conditions.append(
                or_(
                    NewsletterSubscription.email.ilike(pattern),
                    NewsletterSubscription.name.ilike(pattern),
                )
            )
        if filters.is_subscribed is not None:
            conditions.append(
                NewsletterSubscription.is_subscribed.is_(filters.is_subscribed)
            )
        if filters.source is not None:
            conditions.append(NewsletterSubscription.source == filters.source)
        return conditions

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


__all__ = ["NewsletterFilter", "NewsletterRepository"]
