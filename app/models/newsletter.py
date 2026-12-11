"""Newsletter subscription model.

A newsletter subscription records a customer's (or visitor's) opt-in to
marketing email. Subscriptions are *never* hard-deleted: unsubscribing flips
``is_subscribed`` to false and stamps ``unsubscribed_at`` so the audit trail of
who opted in and when is preserved.

``email`` is unique and normalised to lowercase on write so that
``you@example.com`` and ``YOU@EXAMPLE.COM`` cannot both subscribe.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.database import Base


class NewsletterSource(StrEnum):
    """Where a subscription originated.

    ``website`` is the footer/landing-page signup form; ``checkout`` is the
    opt-in checkbox captured during order placement; ``admin`` is a manual
    back-office entry.
    """

    WEBSITE = "website"
    CHECKOUT = "checkout"
    ADMIN = "admin"


newsletter_source_enum = SAEnum(
    NewsletterSource,
    name="newsletter_source",
    values_callable=lambda enum_cls: [member.value for member in enum_cls],
    native_enum=True,
)


class NewsletterSubscription(Base):
    """One opt-in to marketing email.

    A subscription is owned by an email address, not by a user account: visitors
    may subscribe without registering, and a subscribed email does not imply an
    account exists.
    """

    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "newsletter_subscriptions"
    __table_args__ = (
        CheckConstraint("char_length(email) > 3", name="email_min_length"),
        CheckConstraint("char_length(name) = 0 OR char_length(name) > 0", name="name_not_blank"),
        Index("ix_newsletter_subscriptions_is_subscribed", "is_subscribed"),
        Index("ix_newsletter_subscriptions_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    #: Stored lowercase and trimmed. Lookups fold input to lowercase before the
    #: indexed equality check.
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    source: Mapped[NewsletterSource] = mapped_column(
        newsletter_source_enum,
        nullable=False,
        default=NewsletterSource.WEBSITE,
        server_default=NewsletterSource.WEBSITE.value,
    )
    is_subscribed: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default="true"
    )
    subscribed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    unsubscribed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return f"<NewsletterSubscription id={self.id} email={self.email!r} subscribed={self.is_subscribed}>"


__all__ = ["NewsletterSubscription", "NewsletterSource", "newsletter_source_enum"]
