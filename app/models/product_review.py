"""Product review model.

A review is a customer's rating and written feedback for one catalogue item.
Two rules shape the table:

* **One review per customer per product.** The unique ``(product_id, user_id)``
  constraint makes a duplicate submission a database error rather than a bug
  the service has to remember to prevent.
* **Verified buyers only.** ``order_id`` records the delivered order that
  proved the purchase, and ``is_verified_purchase`` keeps that badge on the
  review even if the order is later anonymised (its FK is ``SET NULL``).

Reviews are moderated: ``is_approved`` gates public visibility and the product
rating aggregates. A newly submitted review starts unapproved, so a product's
``rating``/``review_count`` only move once an administrator approves the review.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..core.database import Base

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .product import Product
    from .user import User


class ProductReview(Base):
    """One customer review of one product."""

    # Fetch server-generated timestamps with RETURNING during flush, so reading
    # them in an async context cannot raise MissingGreenlet.
    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "product_reviews"
    __table_args__ = (
        CheckConstraint("rating >= 1 AND rating <= 5", name="rating_range"),
        CheckConstraint("char_length(content) > 0", name="content_not_empty"),
        UniqueConstraint(
            "product_id",
            "user_id",
            name="uq_product_reviews_product_user",
        ),
        Index("ix_product_reviews_product_id", "product_id"),
        Index("ix_product_reviews_user_id", "user_id"),
        Index("ix_product_reviews_is_approved", "is_approved"),
        Index("ix_product_reviews_created_at", "created_at"),
        # Covers "approved reviews for this product", the public listing query.
        Index(
            "ix_product_reviews_product_approved",
            "product_id",
            "is_approved",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: The delivered order that verified the purchase. ``SET NULL`` keeps the
    #: review if the order row is ever removed; the badge is already stored.
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
    )

    #: Whole-star rating, 1-5.
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(150), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)

    is_verified_purchase: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    #: Moderation gate. Only approved reviews are public and counted.
    is_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    moderated_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    moderated_at: Mapped[datetime | None] = mapped_column(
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

    #: ``lazy="raise"`` on the product: public review listings do not need it,
    #: and silently loading a full product (including its gallery) on every row
    #: would be an expensive surprise. Queries that need it opt in explicitly.
    product: Mapped["Product"] = relationship(lazy="raise")
    user: Mapped["User"] = relationship(
        foreign_keys=[user_id], lazy="selectin"
    )

    def __repr__(self) -> str:
        return (
            f"<ProductReview id={self.id} product_id={self.product_id} "
            f"rating={self.rating} approved={self.is_approved}>"
        )


__all__ = ["ProductReview"]
