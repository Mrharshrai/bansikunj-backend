"""Newsletter request/response schemas.

Email addresses are normalised to lowercase and trimmed on write so that
``you@example.com`` and ``YOU@EXAMPLE.COM`` cannot both subscribe.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from ..models.newsletter import NewsletterSource


class NewsletterCreate(BaseModel):
    """Subscribe an email to marketing news."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr
    name: str | None = Field(default=None, max_length=150)
    source: NewsletterSource = NewsletterSource.WEBSITE

    @field_validator("name")
    @classmethod
    def _blank_name_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class NewsletterUpdate(BaseModel):
    """Partial update; only fields present in the body are changed."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, max_length=150)
    source: NewsletterSource | None = None
    is_subscribed: bool | None = None

    @field_validator("name")
    @classmethod
    def _blank_name_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class NewsletterOut(BaseModel):
    """A newsletter subscription as returned to the admin dashboard."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str | None = None
    source: NewsletterSource
    is_subscribed: bool
    subscribed_at: datetime
    unsubscribed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, subscription) -> "NewsletterOut":
        return cls(
            id=subscription.id,
            email=subscription.email,
            name=subscription.name,
            source=subscription.source,
            is_subscribed=subscription.is_subscribed,
            subscribed_at=subscription.subscribed_at,
            unsubscribed_at=subscription.unsubscribed_at,
            created_at=subscription.created_at,
            updated_at=subscription.updated_at,
        )


class NewsletterPage(BaseModel):
    subscriptions: list[NewsletterOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls,
        subscriptions: list[NewsletterOut],
        *,
        total: int,
        page: int,
        limit: int,
    ) -> "NewsletterPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(
            subscriptions=subscriptions,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )


class NewsletterSubscribeIn(BaseModel):
    """Public subscribe request."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr
    name: str | None = Field(default=None, max_length=150)
    source: NewsletterSource = NewsletterSource.WEBSITE

    @field_validator("name")
    @classmethod
    def _blank_name_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class NewsletterUnsubscribeIn(BaseModel):
    """Public unsubscribe request."""

    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr


class NewsletterSubscribeOut(BaseModel):
    """Public subscribe response."""

    email: str
    is_subscribed: bool
    source: NewsletterSource


__all__ = [
    "NewsletterCreate",
    "NewsletterOut",
    "NewsletterPage",
    "NewsletterSubscribeIn",
    "NewsletterSubscribeOut",
    "NewsletterUnsubscribeIn",
    "NewsletterUpdate",
]
