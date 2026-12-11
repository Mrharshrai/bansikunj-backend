"""Inventory persistence: reports, ledger rows, and catalogue movement totals."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models.category import Category
from ..models.inventory_movement import (
    InventoryMovement,
    InventoryMovementType,
    InventoryReason,
)
from ..models.order import Order, OrderItem, OrderStatus
from ..models.product import Product
from ..models.user import User
from .product_repository import like_pattern

#: Orders whose units are still committed but not yet sold.
OPEN_ORDER_STATUSES = (
    OrderStatus.PENDING,
    OrderStatus.CONFIRMED,
    OrderStatus.SHIPPED,
)

_SORT_CLAUSES: dict[str, tuple] = {
    "urgency": (Product.stock_quantity.asc(), Product.name.asc(), Product.id.asc()),
    "name": (Product.name.asc(), Product.id.asc()),
    "stock-asc": (Product.stock_quantity.asc(), Product.name.asc(), Product.id.asc()),
    "stock-desc": (Product.stock_quantity.desc(), Product.name.asc(), Product.id.asc()),
    "updated-desc": (Product.updated_at.desc(), Product.id.asc()),
    "value-desc": (
        (Product.stock_quantity * Product.price).desc(),
        Product.name.asc(),
        Product.id.asc(),
    ),
}

_MOVEMENT_SORT = (
    InventoryMovement.created_at.desc(),
    InventoryMovement.id.desc(),
)

_LIKE_ESCAPE = "\\"


@dataclass(frozen=True, slots=True)
class InventoryFilter:
    q: str | None = None
    category_slug: str | None = None
    status: str = "all"
    include_inactive: bool = False
    low_stock_threshold: int = 10


@dataclass(frozen=True, slots=True)
class MovementFilter:
    product_id: uuid.UUID | None = None
    movement_type: InventoryMovementType | None = None
    reason: str | None = None
    reference_type: str | None = None
    reference_id: str | None = None
    q: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None


def _reserved_subquery():
    return (
        select(
            OrderItem.product_id.label("product_id"),
            func.coalesce(func.sum(OrderItem.quantity), 0).label("quantity"),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status.in_(OPEN_ORDER_STATUSES))
        .group_by(OrderItem.product_id)
        .subquery()
    )


def _sold_subquery():
    return (
        select(
            OrderItem.product_id.label("product_id"),
            func.coalesce(func.sum(OrderItem.quantity), 0).label("quantity"),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status == OrderStatus.DELIVERED)
        .group_by(OrderItem.product_id)
        .subquery()
    )


class InventoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ write
    async def record(
        self,
        *,
        product: Product,
        movement_type: InventoryMovementType,
        reason: InventoryReason | str,
        previous_quantity: int,
        new_quantity: int,
        performed_by: User | None = None,
        performed_by_id: uuid.UUID | None = None,
        note: str | None = None,
        reference_type: str | None = None,
        reference_id: str | None = None,
    ) -> InventoryMovement | None:
        """Insert one ledger row, or return ``None`` for a no-op.

        The caller has already changed ``product.stock_quantity`` under a row
        lock; this method only mirrors that change into the ledger. It does not
        apply the change itself, so there is exactly one writer of the quantity.
        """
        if previous_quantity == new_quantity:
            return None

        resolved_reason = (
            reason.value if isinstance(reason, InventoryReason) else str(reason)
        )
        actor_id = performed_by.id if performed_by is not None else performed_by_id
        movement = InventoryMovement(
            product_id=product.id,
            movement_type=movement_type,
            reason=resolved_reason,
            note=note,
            quantity_change=new_quantity - previous_quantity,
            previous_quantity=previous_quantity,
            new_quantity=new_quantity,
            reference_type=reference_type,
            reference_id=reference_id,
            performed_by_id=actor_id,
            performed_by_name=(
                performed_by.full_name if performed_by is not None else None
            ),
            performed_by_email=(
                performed_by.email if performed_by is not None else None
            ),
        )
        self.session.add(movement)
        await self.session.flush()
        await self.session.refresh(movement)
        return movement

    # ------------------------------------------------------------------- read
    async def page_products(
        self,
        *,
        filters: InventoryFilter,
        sort: str = "urgency",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Product, int, int]], int]:
        conditions = self._product_conditions(filters)
        reserved = _reserved_subquery()
        sold = _sold_subquery()

        total = int(
            (
                await self.session.execute(
                    select(func.count()).select_from(Product).where(*conditions)
                )
            ).scalar_one()
        )

        order_by = _SORT_CLAUSES.get(sort, _SORT_CLAUSES["urgency"])
        result = await self.session.execute(
            select(
                Product,
                func.coalesce(reserved.c.quantity, 0),
                func.coalesce(sold.c.quantity, 0),
            )
            .outerjoin(reserved, reserved.c.product_id == Product.id)
            .outerjoin(sold, sold.c.product_id == Product.id)
            .options(selectinload(Product.category))
            .where(*conditions)
            .order_by(*order_by)
            .limit(limit)
            .offset(offset)
        )
        return [
            (row[0], int(row[1]), int(row[2]))
            for row in result.all()
        ], total

    async def summary(self, *, low_stock_threshold: int) -> dict[str, object]:
        active = Product.is_active.is_(True)
        row = (
            await self.session.execute(
                select(
                    func.count(Product.id),
                    func.count(Product.id).filter(active),
                    func.coalesce(
                        func.sum(Product.stock_quantity).filter(active), 0
                    ),
                    func.coalesce(
                        func.sum(Product.stock_quantity * Product.price).filter(active),
                        Decimal("0.00"),
                    ),
                    func.count(Product.id).filter(
                        active, Product.stock_quantity == 0
                    ),
                    func.count(Product.id).filter(
                        active,
                        Product.stock_quantity.between(1, low_stock_threshold),
                    ),
                )
            )
        ).one()
        total_products, active_products, units, value, out_of_stock, low = row

        reserved = int(
            (
                await self.session.execute(
                    select(func.coalesce(func.sum(OrderItem.quantity), 0))
                    .join(Order, Order.id == OrderItem.order_id)
                    .where(Order.status.in_(OPEN_ORDER_STATUSES))
                )
            ).scalar_one()
        )
        sold = int(
            (
                await self.session.execute(
                    select(func.coalesce(func.sum(OrderItem.quantity), 0))
                    .join(Order, Order.id == OrderItem.order_id)
                    .where(Order.status == OrderStatus.DELIVERED)
                )
            ).scalar_one()
        )
        return {
            "total_products": int(total_products),
            "active_products": int(active_products),
            "available_units": int(units),
            "reserved_units": reserved,
            "sold_units": sold,
            "inventory_value": Decimal(str(value)).quantize(Decimal("0.01")),
            "low_stock": int(low),
            "out_of_stock": int(out_of_stock),
            "in_stock": int(active_products) - int(out_of_stock),
            "low_stock_threshold": low_stock_threshold,
        }

    async def list_movements(
        self,
        *,
        filters: MovementFilter,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[InventoryMovement], int]:
        conditions = self._movement_conditions(filters)
        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(InventoryMovement)
                    .join(Product, Product.id == InventoryMovement.product_id)
                    .where(*conditions)
                )
            ).scalar_one()
        )
        result = await self.session.execute(
            select(InventoryMovement)
            .join(Product, Product.id == InventoryMovement.product_id)
            .options(selectinload(InventoryMovement.product))
            .where(*conditions)
            .order_by(*_MOVEMENT_SORT)
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def latest_for_product(
        self, product_id: uuid.UUID
    ) -> InventoryMovement | None:
        result = await self.session.execute(
            select(InventoryMovement)
            .options(selectinload(InventoryMovement.product))
            .where(InventoryMovement.product_id == product_id)
            .order_by(*_MOVEMENT_SORT)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def movement_summary(
        self,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        product_id: uuid.UUID | None = None,
    ) -> dict[str, object]:
        conditions = []
        if date_from is not None:
            conditions.append(InventoryMovement.created_at >= date_from)
        if date_to is not None:
            conditions.append(InventoryMovement.created_at <= date_to)
        if product_id is not None:
            conditions.append(InventoryMovement.product_id == product_id)

        rows = (
            await self.session.execute(
                select(
                    InventoryMovement.movement_type,
                    InventoryMovement.reason,
                    func.sum(InventoryMovement.quantity_change),
                    func.count(),
                )
                .where(*conditions)
                .group_by(InventoryMovement.movement_type, InventoryMovement.reason)
            )
        ).all()

        by_type: dict[str, int] = {}
        by_reason: dict[str, int] = {}
        total_in = 0
        total_out = 0
        total_movements = 0
        for movement_type, reason, change, count in rows:
            change = int(change)
            type_key = movement_type.value if hasattr(movement_type, "value") else str(movement_type)
            by_type[type_key] = by_type.get(type_key, 0) + change
            by_reason[reason] = by_reason.get(reason, 0) + change
            total_movements += int(count)
            if change > 0:
                total_in += change
            else:
                total_out += -change
        return {
            "total_movements": total_movements,
            "total_in": total_in,
            "total_out": total_out,
            "net_change": total_in - total_out,
            "by_type": by_type,
            "by_reason": by_reason,
        }

    # --------------------------------------------------------------- internal
    def _product_conditions(self, filters: InventoryFilter) -> tuple:
        conditions: list = []
        if not filters.include_inactive:
            conditions.append(Product.is_active.is_(True))
        if filters.status == "out":
            conditions.append(Product.stock_quantity == 0)
        elif filters.status == "low":
            conditions.append(
                Product.stock_quantity.between(1, filters.low_stock_threshold)
            )
        elif filters.status == "in":
            conditions.append(Product.stock_quantity > 0)
        if filters.category_slug:
            conditions.append(
                Product.category_id.in_(
                    select(Category.id).where(
                        Category.slug == filters.category_slug.strip().lower()
                    )
                )
            )
        if filters.q:
            pattern = like_pattern(filters.q.strip())
            conditions.append(
                or_(
                    Product.name.ilike(pattern, escape=_LIKE_ESCAPE),
                    Product.sku.ilike(pattern, escape=_LIKE_ESCAPE),
                    Product.slug.ilike(pattern, escape=_LIKE_ESCAPE),
                )
            )
        return tuple(conditions)

    def _movement_conditions(self, filters: MovementFilter) -> tuple:
        conditions: list = []
        if filters.product_id is not None:
            conditions.append(InventoryMovement.product_id == filters.product_id)
        if filters.movement_type is not None:
            conditions.append(
                InventoryMovement.movement_type == filters.movement_type
            )
        if filters.reason:
            conditions.append(InventoryMovement.reason == filters.reason)
        if filters.reference_type:
            conditions.append(
                InventoryMovement.reference_type == filters.reference_type
            )
        if filters.reference_id:
            conditions.append(InventoryMovement.reference_id == filters.reference_id)
        if filters.date_from is not None:
            conditions.append(InventoryMovement.created_at >= filters.date_from)
        if filters.date_to is not None:
            conditions.append(InventoryMovement.created_at <= filters.date_to)
        if filters.q:
            pattern = like_pattern(filters.q.strip())
            conditions.append(
                or_(
                    Product.name.ilike(pattern, escape=_LIKE_ESCAPE),
                    Product.sku.ilike(pattern, escape=_LIKE_ESCAPE),
                    InventoryMovement.note.ilike(pattern, escape=_LIKE_ESCAPE),
                    InventoryMovement.reference_id.ilike(
                        pattern, escape=_LIKE_ESCAPE
                    ),
                )
            )
        return tuple(conditions)


__all__ = [
    "InventoryFilter",
    "InventoryRepository",
    "MovementFilter",
    "OPEN_ORDER_STATUSES",
]
