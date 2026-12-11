"""Inventory management endpoints.

This router is separate from ``/products`` so the stock dashboard, ledger, and
adjustment actions can evolve without disturbing the catalogue routes. Every
endpoint is read-gated by ``inventory:view``; the adjustment action additionally
requires ``inventory:manage``.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from ...core.dependencies import AdminContext, DbSessionDep, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.permissions import Permission
from ...models.inventory_movement import InventoryMovementType
from ...repositories.inventory_repository import InventoryFilter, MovementFilter
from ...schemas.inventory import (
    InventoryAdjustmentIn,
    InventoryAdjustmentOut,
    InventoryItemOut,
    InventoryMovementOut,
    InventoryMovementPage,
    InventoryMovementSummaryOut,
    InventoryPageOut,
    InventorySort,
    InventoryStatus,
    InventorySummaryOut,
)
from ...schemas.product import ProductOut
from ...services.inventory_service import InventoryService
from ...services.product_service import ProductService

router = APIRouter(prefix="/inventory", tags=["inventory"])

ReadDep = Annotated[AdminContext, Depends(admin_context(Permission.INVENTORY_VIEW))]
WriteDep = Annotated[AdminContext, Depends(admin_context(Permission.INVENTORY_MANAGE))]


def get_inventory_service(session: DbSessionDep) -> InventoryService:
    return InventoryService(session)


InventoryServiceDep = Annotated[InventoryService, Depends(get_inventory_service)]


@router.get(
    "/summary",
    response_model=SuccessEnvelope[InventorySummaryOut],
    summary="Inventory dashboard totals (admin)",
)
async def inventory_summary(
    service: InventoryServiceDep,
    _: ReadDep,
    low_stock_threshold: Annotated[
        int, Query(ge=0, le=10_000_000)
    ] = 10,
) -> SuccessEnvelope[InventorySummaryOut]:
    data = await service.summary(low_stock_threshold=low_stock_threshold)
    return SuccessEnvelope[InventorySummaryOut](
        message="Inventory summary retrieved successfully",
        data=InventorySummaryOut.model_validate(data),
    )


@router.get(
    "/movements/summary",
    response_model=SuccessEnvelope[InventoryMovementSummaryOut],
    summary="Movement ledger totals (admin)",
)
async def movement_summary(
    service: InventoryServiceDep,
    _: ReadDep,
    product: Annotated[str | None, Query(description="Product UUID or slug.")] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> SuccessEnvelope[InventoryMovementSummaryOut]:
    product_id = (await service.get_product(product)).id if product else None
    data = await service.movement_summary(
        date_from=date_from, date_to=date_to, product_id=product_id
    )
    return SuccessEnvelope[InventoryMovementSummaryOut](
        message="Movement summary retrieved successfully",
        data=InventoryMovementSummaryOut.model_validate(data),
    )


@router.get("/movements/export", summary="Export inventory movements as CSV (admin)")
async def export_movements(
    service: InventoryServiceDep,
    _: ReadDep,
    product: Annotated[str | None, Query(description="Product UUID or slug.")] = None,
    movement_type: Annotated[InventoryMovementType | None, Query()] = None,
    reason: Annotated[str | None, Query(max_length=50)] = None,
    reference_type: Annotated[str | None, Query(max_length=30)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> Response:
    product_id = (await service.get_product(product)).id if product else None
    rows, _total = await service.list_movements(
        filters=MovementFilter(
            product_id=product_id,
            movement_type=movement_type,
            reason=reason,
            reference_type=reference_type,
            q=q,
            date_from=date_from,
            date_to=date_to,
        ),
        page=1,
        limit=10_000,
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "movement_id",
            "created_at",
            "product_id",
            "product_name",
            "sku",
            "movement_type",
            "reason",
            "quantity_change",
            "previous_quantity",
            "new_quantity",
            "reference_type",
            "reference_id",
            "performed_by",
            "performed_by_email",
            "note",
        ]
    )
    for row in rows:
        item = InventoryMovementOut.from_entity(row)
        writer.writerow(
            [
                str(item.id),
                item.created_at.isoformat(),
                str(item.product_id),
                item.product_name or "",
                item.sku or "",
                item.movement_type.value,
                item.reason,
                item.quantity_change,
                item.previous_quantity,
                item.new_quantity,
                item.reference_type or "",
                item.reference_id or "",
                item.performed_by_name or "",
                item.performed_by_email or "",
                (item.note or "").replace("\n", " "),
            ]
        )
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="bansikunj-inventory-movements.csv"'
        },
    )


@router.get(
    "/movements",
    response_model=SuccessEnvelope[InventoryMovementPage],
    summary="Stock movement history (admin)",
)
async def list_movements(
    service: InventoryServiceDep,
    _: ReadDep,
    product: Annotated[str | None, Query(description="Product UUID or slug.")] = None,
    movement_type: Annotated[InventoryMovementType | None, Query()] = None,
    reason: Annotated[str | None, Query(max_length=50)] = None,
    reference_type: Annotated[str | None, Query(max_length=30)] = None,
    reference_id: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[InventoryMovementPage]:
    product_id = (await service.get_product(product)).id if product else None
    filters = MovementFilter(
        product_id=product_id,
        movement_type=movement_type,
        reason=reason,
        reference_type=reference_type,
        reference_id=reference_id,
        q=q,
        date_from=date_from,
        date_to=date_to,
    )
    rows, total = await service.list_movements(
        filters=filters, page=page, limit=limit
    )
    return SuccessEnvelope[InventoryMovementPage](
        message="Inventory movements retrieved successfully",
        data=InventoryMovementPage(
            movements=[InventoryMovementOut.from_entity(row) for row in rows],
            total=total,
            page=page,
            limit=limit,
            pages=ProductService.page_count(total, limit),
            filters={
                key: value
                for key, value in {
                    "product": product,
                    "movement_type": (
                        movement_type.value if movement_type is not None else None
                    ),
                    "reason": reason,
                    "reference_type": reference_type,
                    "reference_id": reference_id,
                    "q": q,
                    "date_from": date_from.isoformat() if date_from else None,
                    "date_to": date_to.isoformat() if date_to else None,
                }.items()
                if value is not None
            },
        ),
    )


@router.get(
    "/{reference}/movements",
    response_model=SuccessEnvelope[InventoryMovementPage],
    summary="Movement history for one product (admin)",
)
async def product_movements(
    reference: str,
    service: InventoryServiceDep,
    _: ReadDep,
    movement_type: Annotated[InventoryMovementType | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[InventoryMovementPage]:
    product = await service.get_product(reference)
    rows, total = await service.list_movements(
        filters=MovementFilter(
            product_id=product.id, movement_type=movement_type
        ),
        page=page,
        limit=limit,
    )
    return SuccessEnvelope[InventoryMovementPage](
        message="Product movements retrieved successfully",
        data=InventoryMovementPage(
            movements=[InventoryMovementOut.from_entity(row) for row in rows],
            total=total,
            page=page,
            limit=limit,
            pages=ProductService.page_count(total, limit),
            filters={
                "product": product.slug,
                **(
                    {"movement_type": movement_type.value}
                    if movement_type is not None
                    else {}
                ),
            },
        ),
    )


@router.post(
    "/{reference}/adjust",
    response_model=SuccessEnvelope[InventoryAdjustmentOut],
    summary="Adjust stock with an audited reason (admin)",
)
async def adjust_inventory(
    reference: str,
    payload: InventoryAdjustmentIn,
    service: InventoryServiceDep,
    actor: WriteDep,
) -> SuccessEnvelope[InventoryAdjustmentOut]:
    product, previous, new, movement = await service.adjust(
        reference, payload, performed_by=actor.user
    )
    await actor.record(
        "inventory.adjusted",
        "product",
        str(product.id),
        {
            "mode": payload.mode,
            "previous_quantity": previous,
            "new_quantity": new,
            "delta": new - previous,
            "reason": payload.reason.value,
            "note": payload.note,
            "movement_id": str(movement.id),
        },
    )
    return SuccessEnvelope[InventoryAdjustmentOut](
        message="Stock updated successfully",
        data=InventoryAdjustmentOut(
            product=ProductOut.from_entity(product),
            movement=InventoryMovementOut.from_entity(movement),
            previous_quantity=previous,
            new_quantity=new,
            delta=new - previous,
            reason=payload.reason.value,
            note=payload.note,
        ),
    )


@router.get(
    "",
    response_model=SuccessEnvelope[InventoryPageOut],
    summary="Stock report with reserved and sold counts (admin)",
)
async def list_inventory(
    service: InventoryServiceDep,
    _: ReadDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    status_filter: Annotated[InventoryStatus, Query(alias="status")] = "all",
    include_inactive: Annotated[bool, Query()] = False,
    low_stock_threshold: Annotated[int, Query(ge=0, le=10_000_000)] = 10,
    sort: Annotated[InventorySort, Query()] = "urgency",
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[InventoryPageOut]:
    filters = InventoryFilter(
        q=(q or "").strip() or None,
        category_slug=(category or "").strip() or None,
        status=status_filter,
        include_inactive=include_inactive,
        low_stock_threshold=low_stock_threshold,
    )
    rows, total = await service.page(
        filters=filters, sort=sort, page=page, limit=limit
    )
    return SuccessEnvelope[InventoryPageOut](
        message="Inventory retrieved successfully",
        data=InventoryPageOut(
            products=[
                InventoryItemOut.from_entity(
                    product,
                    reserved_quantity=reserved,
                    sold_quantity=sold,
                    low_stock_threshold=low_stock_threshold,
                )
                for product, reserved, sold in rows
            ],
            total=total,
            page=page,
            limit=limit,
            pages=ProductService.page_count(total, limit),
            sort=sort,
            filters={
                key: value
                for key, value in {
                    "q": filters.q,
                    "category": filters.category_slug,
                    "status": filters.status if filters.status != "all" else None,
                    "include_inactive": filters.include_inactive or None,
                }.items()
                if value is not None
            },
            low_stock_threshold=low_stock_threshold,
        ),
    )


__all__ = ["router"]
