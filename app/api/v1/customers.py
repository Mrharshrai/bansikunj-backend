"""Customer administration endpoints.

Every route is admin-scoped and owner-oblivious: an administrator can read any
customer's profile, addresses and order history. Authentication secrets are
never returned.
"""
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from ...core.dependencies import AdminContext, DbSessionDep, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.permissions import Permission
from ...repositories.user_repository import CustomerFilter
from ...schemas.customer import (
    CustomerAddressOut,
    CustomerOrderOut,
    CustomerOut,
    CustomerPage,
    CustomerStatusUpdate,
)
from ...schemas.order import OrderOut, OrderPage
from ...schemas.user import UserOut
from ...services.customer_service import CustomerService

router = APIRouter(prefix="/customers", tags=["customers"])
CustomerReadDep = Annotated[
    AdminContext, Depends(admin_context(Permission.CUSTOMERS_VIEW))
]
CustomerManageDep = Annotated[
    AdminContext, Depends(admin_context(Permission.CUSTOMERS_MANAGE))
]


def get_customer_service(session: DbSessionDep) -> CustomerService:
    return CustomerService(session)


CustomerServiceDep = Annotated[CustomerService, Depends(get_customer_service)]


@router.get(
    "", response_model=SuccessEnvelope[CustomerPage], summary="List customers (admin)"
)
async def list_customers(
    service: CustomerServiceDep,
    _: CustomerReadDep,
    q: Annotated[str | None, Query(description="Match name, email or phone.")] = None,
    is_active: Annotated[
        bool | None, Query(description="Only active or only inactive customers.")
    ] = None,
    created_from: Annotated[
        datetime | None, Query(description="Registered on or after this instant.")
    ] = None,
    created_to: Annotated[
        datetime | None, Query(description="Registered on or before this instant.")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[CustomerPage]:
    customers, total = await service.list(
        filters=CustomerFilter(
            q=q,
            is_active=is_active,
            created_from=created_from,
            created_to=created_to,
        ),
        limit=limit,
        offset=(page - 1) * limit,
    )
    out = []
    for user in customers:
        stats = await service.users.customer_stats(user.id)
        addresses = await service.addresses(user.id)
        recent = await service.orders(user.id, limit=5, offset=0)
        out.append(
            CustomerOut(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                phone=user.phone,
                role=user.role.value,
                is_active=user.is_active,
                is_email_verified=user.is_email_verified,
                created_at=user.created_at,
                updated_at=user.updated_at,
                total_orders=int(stats["total_orders"]),
                lifetime_spending=stats["lifetime_spending"],
                last_order_at=stats["last_order_at"],
                addresses=[CustomerAddressOut.model_validate(a) for a in addresses],
                recent_orders=[
                    CustomerOrderOut(
                        id=order.id,
                        status=order.status,
                        payment_method=order.payment_method,
                        payment_status=order.payment_status,
                        customer_name=order.customer_name,
                        address=order.address_display,
                        item_count=order.item_count,
                        line_count=order.line_count,
                        subtotal=order.subtotal,
                        delivery_charge=order.delivery_charge,
                        discount=order.discount,
                        total=order.total,
                        created_at=order.created_at,
                        updated_at=order.updated_at,
                    )
                    for order in recent[0]
                ],
            )
        )
    return SuccessEnvelope(
        message="Customers retrieved successfully",
        data=CustomerPage.build(out, total=total, page=page, limit=limit),
    )


@router.get(
    "/{user_id}",
    response_model=SuccessEnvelope[CustomerOut],
    summary="Get a customer profile (admin)",
)
async def get_customer(
    user_id: Annotated[uuid.UUID, Path(description="Customer id")],
    service: CustomerServiceDep,
    _: CustomerReadDep,
) -> SuccessEnvelope[CustomerOut]:
    user = await service.get(user_id)
    stats = await service.users.customer_stats(user.id)
    addresses = await service.addresses(user.id)
    recent = await service.orders(user.id, limit=5, offset=0)
    return SuccessEnvelope(
        message="Customer retrieved successfully",
        data=CustomerOut(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            phone=user.phone,
            role=user.role.value,
            is_active=user.is_active,
            is_email_verified=user.is_email_verified,
            created_at=user.created_at,
            updated_at=user.updated_at,
            total_orders=int(stats["total_orders"]),
            lifetime_spending=stats["lifetime_spending"],
            last_order_at=stats["last_order_at"],
            addresses=[CustomerAddressOut.model_validate(a) for a in addresses],
            recent_orders=[
                CustomerOrderOut(
                    id=order.id,
                    status=order.status,
                    payment_method=order.payment_method,
                    payment_status=order.payment_status,
                    customer_name=order.customer_name,
                    address=order.address_display,
                    item_count=order.item_count,
                    line_count=order.line_count,
                    subtotal=order.subtotal,
                    delivery_charge=order.delivery_charge,
                    discount=order.discount,
                    total=order.total,
                    created_at=order.created_at,
                    updated_at=order.updated_at,
                )
                for order in recent[0]
            ],
        ),
    )


@router.patch(
    "/{user_id}/status",
    response_model=SuccessEnvelope[CustomerOut],
    summary="Activate or deactivate a customer (admin)",
)
async def set_customer_status(
    user_id: Annotated[uuid.UUID, Path(description="Customer id")],
    payload: CustomerStatusUpdate,
    service: CustomerServiceDep,
    admin: CustomerManageDep,
) -> SuccessEnvelope[CustomerOut]:
    """Enable or disable a customer account and record who did it."""
    user = await service.set_active(
        user_id, payload.is_active, actor_id=admin.user.id
    )
    await admin.record(
        "customer.status_changed",
        "user",
        str(user_id),
        {"is_active": payload.is_active},
    )
    stats = await service.users.customer_stats(user.id)
    addresses = await service.addresses(user.id)
    recent = await service.orders(user.id, limit=5, offset=0)
    return SuccessEnvelope(
        message="Customer status updated successfully",
        data=CustomerOut(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            phone=user.phone,
            role=user.role.value,
            is_active=user.is_active,
            is_email_verified=user.is_email_verified,
            created_at=user.created_at,
            updated_at=user.updated_at,
            total_orders=int(stats["total_orders"]),
            lifetime_spending=stats["lifetime_spending"],
            last_order_at=stats["last_order_at"],
            addresses=[CustomerAddressOut.model_validate(a) for a in addresses],
            recent_orders=[
                CustomerOrderOut(
                    id=order.id,
                    status=order.status,
                    payment_method=order.payment_method,
                    payment_status=order.payment_status,
                    customer_name=order.customer_name,
                    address=order.address_display,
                    item_count=order.item_count,
                    line_count=order.line_count,
                    subtotal=order.subtotal,
                    delivery_charge=order.delivery_charge,
                    discount=order.discount,
                    total=order.total,
                    created_at=order.created_at,
                    updated_at=order.updated_at,
                )
                for order in recent[0]
            ],
        ),
    )


@router.get(
    "/{user_id}/orders",
    response_model=SuccessEnvelope[OrderPage],
    summary="A customer's orders (admin)",
)
async def customer_orders(
    user_id: Annotated[uuid.UUID, Path(description="Customer id")],
    service: CustomerServiceDep,
    _: CustomerReadDep,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[OrderPage]:
    orders, total = await service.orders(
        user_id, limit=limit, offset=(page - 1) * limit
    )
    return SuccessEnvelope(
        message="Customer orders retrieved successfully",
        data=OrderPage.build(
            [OrderOut.from_entity(order) for order in orders],
            total=total,
            page=page,
            limit=limit,
        ),
    )


__all__ = ["router"]
