"""Append-only audit trail for every change to a product's sellable stock.

``products.stock_quantity`` is the current available quantity. This table records
how it got there: the previous value, the signed change, the resulting value, who
did it, and what it was for. Orders and manual adjustments both write here in the
same transaction as the quantity change, so the ledger can never disagree with
the product row.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..core.database import Base


class InventoryMovementType(StrEnum):
    """What kind of stock movement this row represents."""

    INITIAL = "initial"
    RESTOCK = "restock"
    REDUCTION = "reduction"
    ADJUSTMENT = "adjustment"
    SALE = "sale"
    CANCELLATION = "cancellation"


class InventoryReason(StrEnum):
    """Why the movement happened.

    Stored as text rather than a native enum so a future reason can be added
    without a database type migration. The API validates the values it accepts.
    """

    INITIAL = "initial"
    RESTOCK = "restock"
    CORRECTION = "correction"
    DAMAGED = "damaged"
    EXPIRED = "expired"
    LOST = "lost"
    RETURNED = "returned"
    SALE = "sale"
    CANCELLATION = "cancellation"
    OTHER = "other"


inventory_movement_type_enum = SAEnum(
    InventoryMovementType,
    name="inventory_movement_type",
    values_callable=lambda enum_cls: [member.value for member in enum_cls],
    native_enum=True,
)


class InventoryMovement(Base):
    """One immutable row per stock change."""

    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "inventory_movements"
    __table_args__ = (
        CheckConstraint("quantity_change <> 0", name="quantity_change_non_zero"),
        CheckConstraint(
            "previous_quantity >= 0", name="previous_quantity_non_negative"
        ),
        CheckConstraint("new_quantity >= 0", name="new_quantity_non_negative"),
        CheckConstraint(
            "new_quantity = previous_quantity + quantity_change",
            name="quantity_consistent",
        ),
        CheckConstraint("char_length(reason) > 0", name="reason_not_empty"),
        Index(
            "ix_inventory_movements_product_created_at",
            "product_id",
            "created_at",
        ),
        Index("ix_inventory_movements_created_at", "created_at"),
        Index("ix_inventory_movements_type", "movement_type"),
        Index("ix_inventory_movements_reason", "reason"),
        Index(
            "ix_inventory_movements_reference",
            "reference_type",
            "reference_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )

    movement_type: Mapped[InventoryMovementType] = mapped_column(
        inventory_movement_type_enum, nullable=False
    )
    #: Machine-readable code from :class:`InventoryReason`.
    reason: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=InventoryReason.OTHER.value,
        server_default=InventoryReason.OTHER.value,
    )
    #: Free-text detail supplied by an administrator.
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)

    quantity_change: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    new_quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    #: ``order``, ``product``, ``import``, ... plus the id/value being referenced.
    reference_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    performed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Snapshots so the audit trail remains readable after an account is removed.
    performed_by_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    performed_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)

    #: ``clock_timestamp()`` gives each row a distinct value inside a transaction,
    #: which ``now()`` (transaction start time) would not.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )

    product: Mapped["Product"] = relationship(lazy="selectin")  # noqa: F821
    performed_by: Mapped["User | None"] = relationship(lazy="selectin")  # noqa: F821

    def __repr__(self) -> str:
        return (
            f"<InventoryMovement id={self.id} product_id={self.product_id} "
            f"{self.previous_quantity}->{self.new_quantity}>"
        )


__all__ = [
    "InventoryMovement",
    "InventoryMovementType",
    "InventoryReason",
    "inventory_movement_type_enum",
]
