"""Order endpoints.

Customer routes are owner-scoped: a caller sees only their own orders, and
another customer's order id is a 404 rather than a 403. Admin routes allow
listing all orders and advancing order status.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status

from ...core.dependencies import AdminContext, CurrentUser, DbSessionDep, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.permissions import Permission
from ...models.order import (
    ALLOWED_TRANSITIONS,
    CANCELLABLE_STATUSES,
    OrderStatus,
    PaymentMethod,
)
from ...models.payment import PaymentStatus
from ...schemas.admin_order import (
    AdminInvoice,
    AdminOrderDetail,
    AdminOrderExportRow,
    AdminOrderStats,
    AdminPaymentSummary,
    AdminCustomerOut,
    AllowedTransitionsOut,
    OrderStatusHistoryOut,
)
from ...schemas.order import OrderCreate, OrderOut, OrderPage, OrderStatusUpdate
from ...services.order_service import OrderService

router = APIRouter(prefix="/orders", tags=["orders"])
AdminReadDep = Annotated[AdminContext, Depends(admin_context(Permission.ORDERS_VIEW))]
AdminWriteDep = Annotated[AdminContext, Depends(admin_context(Permission.ORDERS_MANAGE))]


def get_order_service(session: DbSessionDep) -> OrderService:
    return OrderService(session)


OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]


def allowed_out(order) -> AllowedTransitionsOut:
    order_of_status = [
        OrderStatus.PENDING,
        OrderStatus.CONFIRMED,
        OrderStatus.SHIPPED,
        OrderStatus.DELIVERED,
        OrderStatus.CANCELLED,
    ]
    return AllowedTransitionsOut(
        order_id=order.id,
        status=order.status,
        allowed=sorted(
            ALLOWED_TRANSITIONS.get(order.status, frozenset()),
            key=lambda value: order_of_status.index(value),
        ),
        can_cancel=order.status in CANCELLABLE_STATUSES,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[OrderOut],
    summary="Place an order",
)
async def place_order(
    payload: OrderCreate, service: OrderServiceDep, user: CurrentUser
) -> SuccessEnvelope[OrderOut]:
    """Place an order, decrementing stock and consuming the purchased lines.

    The body carries no prices. Send ``items`` to buy an explicit list, or omit
    it to buy the whole server cart. Either way every amount is computed from
    the catalogue, and the request cannot influence what is charged.
    """
    order = await service.place(user, payload)
    return SuccessEnvelope[OrderOut](
        message="Order placed successfully", data=OrderOut.from_entity(order)
    )


@router.get("", response_model=SuccessEnvelope[OrderPage], summary="List my orders")
async def list_orders(
    service: OrderServiceDep,
    user: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[OrderPage]:
    """The caller's orders, newest first. Never another customer's."""
    rows, total = await service.list_for_user(user.id, page=page, limit=limit)
    return SuccessEnvelope[OrderPage](
        message="Orders retrieved successfully",
        data=OrderPage.build(
            [OrderOut.from_entity(row) for row in rows], total=total, page=page, limit=limit
        ),
    )


@router.get(
    "/admin/all",
    response_model=SuccessEnvelope[OrderPage],
    summary="List all orders (admin)",
)
async def list_all_orders(
    service: OrderServiceDep,
    _: AdminReadDep,
    status_filter: Annotated[OrderStatus | None, Query(alias="status")] = None,
    payment_status: Annotated[PaymentStatus | None, Query()] = None,
    payment_method: Annotated[PaymentMethod | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[OrderPage]:
    rows, total = await service.list_all(
        status=status_filter,
        payment_status=payment_status,
        payment_method=payment_method,
        q=q,
        date_from=date_from,
        date_to=date_to,
        page=page,
        limit=limit,
    )
    return SuccessEnvelope[OrderPage](
        message="Orders retrieved successfully",
        data=OrderPage.build(
            [OrderOut.from_entity(row) for row in rows], total=total, page=page, limit=limit
        ),
    )


@router.get(
    "/admin/stats",
    response_model=SuccessEnvelope[AdminOrderStats],
    summary="Order dashboard statistics (admin)",
)
async def admin_order_stats(
    service: OrderServiceDep,
    _: AdminReadDep,
) -> SuccessEnvelope[AdminOrderStats]:
    stats = AdminOrderStats.model_validate(await service.stats())
    return SuccessEnvelope[AdminOrderStats](
        message="Order statistics retrieved successfully", data=stats
    )


@router.get(
    "/admin/export",
    summary="Export orders as CSV (admin)",
)
async def export_orders(
    service: OrderServiceDep,
    _: AdminReadDep,
    status_filter: Annotated[OrderStatus | None, Query(alias="status")] = None,
    payment_status: Annotated[PaymentStatus | None, Query()] = None,
    payment_method: Annotated[PaymentMethod | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> Response:
    rows, _total = await service.list_all(
        status=status_filter,
        payment_status=payment_status,
        payment_method=payment_method,
        q=q,
        date_from=date_from,
        date_to=date_to,
        page=1,
        limit=10000,
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "order_id",
            "invoice_number",
            "placed_at",
            "status",
            "payment_method",
            "payment_status",
            "customer_name",
            "customer_email",
            "customer_phone",
            "address",
            "item_count",
            "line_count",
            "subtotal",
            "delivery_charge",
            "discount",
            "total",
        ]
    )
    for order in rows:
        row = AdminOrderExportRow.from_order(order)
        writer.writerow(
            [
                str(row.order_id),
                row.invoice_number,
                row.placed_at.isoformat(),
                row.status.value,
                row.payment_method.value,
                row.payment_status.value,
                row.customer_name,
                row.customer_email,
                row.customer_phone,
                row.address,
                row.item_count,
                row.line_count,
                f"{row.subtotal:.2f}",
                f"{row.delivery_charge:.2f}",
                f"{row.discount:.2f}",
                f"{row.total:.2f}",
            ]
        )
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="bansikunj-orders.csv"'},
    )


@router.get(
    "/admin/{order_id}/invoice",
    response_model=SuccessEnvelope[AdminInvoice],
    summary="Build an order invoice (admin)",
)
async def order_invoice(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    _: AdminReadDep,
) -> SuccessEnvelope[AdminInvoice]:
    order = await service.get_any(order_id)
    return SuccessEnvelope[AdminInvoice](
        message="Invoice generated successfully",
        data=AdminInvoice.from_order(order),
    )


@router.get(
    "/admin/{order_id}/transitions",
    response_model=SuccessEnvelope[AllowedTransitionsOut],
    summary="Allowed status transitions (admin)",
)
async def order_transitions(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    _: AdminReadDep,
) -> SuccessEnvelope[AllowedTransitionsOut]:
    order = await service.get_any(order_id)
    return SuccessEnvelope[AllowedTransitionsOut](
        message="Allowed transitions retrieved successfully",
        data=allowed_out(order),
    )


@router.post(
    "/admin/{order_id}/cancel",
    response_model=SuccessEnvelope[OrderOut],
    summary="Cancel any order (admin)",
)
async def admin_cancel_order(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    admin: AdminWriteDep,
) -> SuccessEnvelope[OrderOut]:
    order = await service.admin_update_status(
        order_id,
        OrderStatus.CANCELLED,
        changed_by=admin.user.id,
        note="Cancelled by administrator",
    )
    await admin.record(
        "order.cancelled",
        "order",
        str(order_id),
        {"status": order.status.value, "actor": str(admin.user.id)},
    )
    return SuccessEnvelope[OrderOut](
        message="Order cancelled successfully", data=OrderOut.from_entity(order)
    )


@router.patch(
    "/admin/{order_id}/status",
    response_model=SuccessEnvelope[OrderOut],
    summary="Update order status (admin)",
)
async def update_order_status(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    payload: OrderStatusUpdate,
    service: OrderServiceDep,
    admin: AdminWriteDep,
) -> SuccessEnvelope[OrderOut]:
    order = await service.admin_update_status(
        order_id, payload.status, changed_by=admin.user.id, note=payload.note
    )
    await admin.record(
        "order.status_changed",
        "order",
        str(order_id),
        {"status": payload.status.value, "note": payload.note},
    )
    return SuccessEnvelope[OrderOut](
        message="Order status updated successfully", data=OrderOut.from_entity(order)
    )


@router.get(
    "/admin/{order_id}",
    response_model=SuccessEnvelope[AdminOrderDetail],
    summary="Get any order with full admin details",
)
async def get_any_order(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    _: AdminReadDep,
) -> SuccessEnvelope[AdminOrderDetail]:
    order, history, payment, user = await service.admin_detail(order_id)
    return SuccessEnvelope[AdminOrderDetail](
        message="Order retrieved successfully",
        data=AdminOrderDetail(
            order=OrderOut.from_entity(order),
            customer=AdminCustomerOut.from_order(order, user),
            payment=AdminPaymentSummary.from_entity(payment) if payment is not None else None,
            status_history=[
                OrderStatusHistoryOut.from_entity(entry) for entry in history
            ],
            allowed_transitions=allowed_out(order),
        ),
    )


@router.get("/{order_id}", response_model=SuccessEnvelope[OrderOut], summary="Get an order")
async def get_order(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    user: CurrentUser,
) -> SuccessEnvelope[OrderOut]:
    """One of the caller's own orders."""
    order = await service.get(user.id, order_id)
    return SuccessEnvelope[OrderOut](
        message="Order retrieved successfully", data=OrderOut.from_entity(order)
    )


@router.post(
    "/{order_id}/cancel",
    response_model=SuccessEnvelope[OrderOut],
    summary="Cancel an order",
)
async def cancel_order(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    user: CurrentUser,
) -> SuccessEnvelope[OrderOut]:
    """Cancel an order and return its stock to the catalogue.

    Allowed until the order ships. Cancelling an already-cancelled, delivered,
    or otherwise terminal order is a 409 rather than a silent success, because
    a silent success would hide a double-click that also released stock.
    """
    order = await service.cancel(user, order_id)
    return SuccessEnvelope[OrderOut](
        message="Order cancelled successfully", data=OrderOut.from_entity(order)
    )


@router.post(
    "/{order_id}/receive",
    response_model=SuccessEnvelope[OrderOut],
    summary="Confirm delivery",
)
async def confirm_delivery(
    order_id: Annotated[uuid.UUID, Path(description="Order id")],
    service: OrderServiceDep,
    user: CurrentUser,
) -> SuccessEnvelope[OrderOut]:
    """Confirm the caller received the order.

    Once the order is ``delivered`` the customer can review the items it
    contained; repeating the call is idempotent.
    """
    order = await service.confirm_delivery(user.id, order_id)
    return SuccessEnvelope[OrderOut](
        message="Delivery confirmed. You can now review your items.",
        data=OrderOut.from_entity(order),
    )


__all__ = ["router"]
