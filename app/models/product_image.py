"""Product gallery image model.

A product has one legacy cover (``Product.image_url``) and any number of gallery
images here. The cover mirrors whichever gallery row is marked primary, so the
storefront can keep reading a single column while the admin manages a gallery.

The image bytes live in object storage (see ``services/image_storage.py``); the
database stores only the URL and metadata, never the binary itself.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..core.database import Base


class ProductImage(Base):
    __mapper_args__ = {"eager_defaults": True}

    __tablename__ = "product_images"
    __table_args__ = (
        CheckConstraint("display_order >= 0", name="display_order_non_negative"),
        CheckConstraint("char_length(url) > 0", name="url_not_empty"),
        Index("ix_product_images_product_id", "product_id"),
        # At most one primary per product. Partial, because every non-primary row
        # would otherwise collide on ``false``.
        Index(
            "uq_product_images_primary",
            "product_id",
            unique=True,
            postgresql_where=text("is_primary"),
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

    url: Mapped[str] = mapped_column(String(500), nullable=False)
    #: Provider-side path (local relative path or Cloudinary ``public_id``),
    #: needed to delete the object when its row is removed. Backfilled legacy
    #: images have no known key and are left untouched.
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    alt_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="images")  # noqa: F821

    def __repr__(self) -> str:
        return f"<ProductImage id={self.id} product_id={self.product_id} primary={self.is_primary}>"
