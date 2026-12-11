"""Customer testimonial model.

A testimonial is a piece of social proof for the homepage. Testimonials are
moderated: ``is_approved`` gates public visibility and ``is_featured`` promotes
a testimonial into the homepage carousel. ``display_order`` decides where an
approved testimonial sits in the listing.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..core.database import Base


class Testimonial(Base):
    """One customer testimonial.

    ``is_approved`` is the moderation gate: unapproved testimonials are never
    returned by the public listing. ``is_featured`` promotes an approved
    testimonial into the homepage carousel. ``rating`` is a whole number 1-5.
    """

    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "testimonials"
    __table_args__ = (
        CheckConstraint("char_length(name) > 0", name="name_not_empty"),
        CheckConstraint("char_length(content) > 0", name="content_not_empty"),
        CheckConstraint("rating >= 1 AND rating <= 5", name="rating_range"),
        CheckConstraint("display_order >= 0", name="display_order_non_negative"),
        Index("ix_testimonials_is_approved", "is_approved"),
        Index("ix_testimonials_is_featured", "is_featured"),
        Index("ix_testimonials_display_order", "display_order"),
        Index("ix_testimonials_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    role: Mapped[str | None] = mapped_column(String(150), nullable=True)
    #: The customer's own words.
    content: Mapped[str] = mapped_column(Text, nullable=False)
    #: Whole-star rating, 1-5.
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    is_approved: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    is_featured: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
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
        return f"<Testimonial id={self.id} name={self.name!r} rating={self.rating} approved={self.is_approved}>"


__all__ = ["Testimonial"]
