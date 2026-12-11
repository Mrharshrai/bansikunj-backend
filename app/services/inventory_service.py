"""Inventory reporting, ledger queries, and manual adjustment orchestration."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, NotFoundError
from ..models.inventory_movement import InventoryMovement, InventoryMovementType
from ..models.product import Product
from ..models.user import User
from ..repositories.inventory_repository import (
    InventoryFilter,
    InventoryRepository,
    MovementFilter,
)
from ..repositories.product_repository import ProductRepository
from ..schemas.inventory import InventoryAdjustmentIn
from ..schemas.product import StockAdjustment
from .product_service import ProductService


class InventoryService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.inventory = InventoryRepository(session)
        self.products = ProductRepository(session)
        self.product_service = ProductService(session)

    async def page(
        self,
        *,
        filters: InventoryFilter,
        sort: str,
        page: int,
        limit: int,
    ) -> tuple[list[tuple[Product, int, int]], int]:
        return await self.inventory.page_products(
            filters=filters,
            sort=sort,
            limit=limit,
            offset=(page - 1) * limit,
        )

    async def summary(self, *, low_stock_threshold: int) -> dict[str, object]:
        return await self.inventory.summary(
            low_stock_threshold=low_stock_threshold
        )

    async def get_product(self, reference: str | uuid.UUID) -> Product:
        product = await self.products.get_by_id_or_slug(
            reference, include_inactive=True
        )
        if product is None:
            raise NotFoundError("Product not found", error_code="product_not_found")
        return product

    async def list_movements(
        self,
        *,
        filters: MovementFilter,
        page: int = 1,
        limit: int = 20,
    ) -> tuple[list[InventoryMovement], int]:
        return await self.inventory.list_movements(
            filters=filters,
            limit=limit,
            offset=(page - 1) * limit,
        )

    async def movement_summary(
        self,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        product_id: uuid.UUID | None = None,
    ) -> dict[str, object]:
        return await self.inventory.movement_summary(
            date_from=date_from,
            date_to=date_to,
            product_id=product_id,
        )

    async def adjust(
        self,
        reference: str | uuid.UUID,
        payload: InventoryAdjustmentIn,
        *,
        performed_by: User | None = None,
    ) -> tuple[Product, int, int, InventoryMovement]:
        """Translate the UI's add/reduce/set intent into a stock adjustment."""
        if payload.mode == "add":
            stock = StockAdjustment(delta=payload.quantity, reason=payload.reason.value)
        elif payload.mode == "reduce":
            stock = StockAdjustment(delta=-payload.quantity, reason=payload.reason.value)
        else:
            stock = StockAdjustment(quantity=payload.quantity, reason=payload.reason.value)

        product, previous, new = await self.product_service.adjust_stock(
            reference,
            stock,
            performed_by=performed_by,
            reason_code=payload.reason.value,
            note=payload.note,
        )
        movement = self.product_service.last_movement
        if movement is None:
            raise ConflictError(
                "The requested quantity is already the current stock level",
                error_code="no_stock_change",
                details={"stock_quantity": previous},
            )
        return product, previous, new, movement

    @staticmethod
    def movement_type_for(delta: int, *, absolute: bool) -> InventoryMovementType:
        if absolute:
            return InventoryMovementType.ADJUSTMENT
        return (
            InventoryMovementType.RESTOCK
            if delta > 0
            else InventoryMovementType.REDUCTION
        )


__all__ = ["InventoryService"]
