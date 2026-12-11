"""Product review request/response schemas."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ReviewCreate(BaseModel):
    """A customer's new review. The product comes from the URL."""

    model_config = ConfigDict(str_strip_whitespace=True)

    rating: int = Field(ge=1, le=5)
    title: str | None = Field(default=None, max_length=150)
    content: str = Field(min_length=1, max_length=5000)

    @field_validator("title")
    @classmethod
    def _blank_title_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class ReviewUpdate(BaseModel):
    """Partial update; only fields present in the body are changed."""

    model_config = ConfigDict(str_strip_whitespace=True)

    rating: int | None = Field(default=None, ge=1, le=5)
    title: str | None = Field(default=None, max_length=150)
    content: str | None = Field(default=None, max_length=5000)

    @field_validator("title")
    @classmethod
    def _blank_title_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


def _base_fields(review) -> dict:
    """Fields shared by the public and admin representations.

    Relationships are read from ``__dict__`` rather than through an attribute
    access: ``ProductReview.product`` is configured ``lazy="raise"`` to catch
    accidental N+1 loads, and a public listing has no need for the product row
    (the caller already knows which product it asked about).
    """
    user = review.__dict__.get("user")
    product = review.__dict__.get("product")
    return {
        "id": review.id,
        "product_id": review.product_id,
        "rating": review.rating,
        "title": review.title,
        "content": review.content,
        "is_verified_purchase": review.is_verified_purchase,
        "is_approved": review.is_approved,
        "reviewer_name": getattr(user, "full_name", None),
        "product_name": getattr(product, "name", None),
        "product_slug": getattr(product, "slug", None),
        "created_at": review.created_at,
        "updated_at": review.updated_at,
    }


class ReviewOut(BaseModel):
    """A review as returned to the storefront and to its author."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    rating: int
    title: str | None = None
    content: str
    is_verified_purchase: bool
    is_approved: bool
    reviewer_name: str | None = None
    product_name: str | None = None
    product_slug: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, review) -> "ReviewOut":
        return cls(**_base_fields(review))


class AdminReviewOut(ReviewOut):
    """A review with the moderation and identity fields an admin needs."""

    user_id: uuid.UUID
    reviewer_email: str | None = None
    order_id: uuid.UUID | None = None
    moderated_by_id: uuid.UUID | None = None
    moderated_at: datetime | None = None

    @classmethod
    def from_entity(cls, review) -> "AdminReviewOut":
        user = review.__dict__.get("user")
        return cls(
            **_base_fields(review),
            user_id=review.user_id,
            reviewer_email=getattr(user, "email", None),
            order_id=review.order_id,
            moderated_by_id=review.moderated_by_id,
            moderated_at=review.moderated_at,
        )


class RatingBucket(BaseModel):
    """How many approved reviews carry one star value."""

    rating: int
    count: int


class RatingSummary(BaseModel):
    """Aggregate rating for a product, plus the 5-to-1 distribution."""

    average: float | None = None
    count: int = 0
    distribution: list[RatingBucket] = Field(default_factory=list)

    @classmethod
    def build(cls, counts: dict[int, int]) -> "RatingSummary":
        count = sum(counts.values())
        average = (
            round(sum(rating * total for rating, total in counts.items()) / count, 1)
            if count
            else None
        )
        return cls(
            average=average,
            count=count,
            distribution=[
                RatingBucket(rating=rating, count=counts.get(rating, 0))
                for rating in range(5, 0, -1)
            ],
        )


class ReviewPage(BaseModel):
    """Envelope ``data`` for a product's public review listing.

    ``my_review`` and ``can_review`` let the product page render the right call
    to action without a second round trip.
    """

    reviews: list[ReviewOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 10
    pages: int = 0
    summary: RatingSummary = Field(default_factory=RatingSummary)
    my_review: ReviewOut | None = None
    can_review: bool = False

    @classmethod
    def build(
        cls,
        reviews: list[ReviewOut],
        *,
        total: int,
        page: int,
        limit: int,
        summary: RatingSummary,
        my_review: ReviewOut | None = None,
        can_review: bool = False,
    ) -> "ReviewPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(
            reviews=reviews,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
            summary=summary,
            my_review=my_review,
            can_review=can_review,
        )


class AdminReviewPage(BaseModel):
    """Envelope ``data`` for the admin review listing."""

    reviews: list[AdminReviewOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls,
        reviews: list[AdminReviewOut],
        *,
        total: int,
        page: int,
        limit: int,
    ) -> "AdminReviewPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(
            reviews=reviews,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )


class UserReviewPage(BaseModel):
    """Envelope ``data`` for a customer's own review history."""

    reviews: list[ReviewOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls,
        reviews: list[ReviewOut],
        *,
        total: int,
        page: int,
        limit: int,
    ) -> "UserReviewPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(
            reviews=reviews,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )


__all__ = [
    "AdminReviewOut",
    "AdminReviewPage",
    "RatingBucket",
    "RatingSummary",
    "ReviewCreate",
    "ReviewOut",
    "ReviewPage",
    "ReviewUpdate",
    "UserReviewPage",
]
