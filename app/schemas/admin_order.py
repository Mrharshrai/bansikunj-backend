from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ..models.order import OrderStatus, PaymentMethod
from ..models.payment import PaymentStatus
from .order import OrderOut, ShippingAddressOut

SELLER_NAME = "Bansikunj Bake House"
SELLER_ADDRESS = "Pune, Maharashtra, India"
SELLER_EMAIL = "support@bansikunj.example"
SELLER_PHONE = "9876543210"


class OrderStatusHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    from_status: OrderStatus | None = None
    to_status: OrderStatus
    changed_by_id: uuid.UUID | None = None
    note: str | None = None
    created_at: datetime

    @classmethod
    def from_entity(cls, entry) -> "OrderStatusHistoryOut":
        return cls(
            id=entry.id,
            from_status=entry.from_status,
            to_status=entry.to_status,
            changed_by_id=entry.changed_by_id,
            note=entry.note,
            created_at=entry.created_at,
        )


class AdminCustomerOut(BaseModel):
    id: uuid.UUID
    full_name: str
    email: str
    phone: str | None = None
    role: str
    is_active: bool
    is_email_verified: bool
    created_at: datetime | None = None
    account_exists: bool

    @classmethod
    def from_order(cls, order, user=None) -> "AdminCustomerOut":
        return cls(
            id=order.user_id,
            full_name=user.full_name if user is not None else order.customer_name,
            email=user.email if user is not None else order.customer_email,
            phone=user.phone if user is not None else order.customer_phone,
            role=user.role.value if user is not None else "customer",
            is_active=user.is_active if user is not None else False,
            is_email_verified=user.is_email_verified if user is not None else False,
            created_at=user.created_at if user is not None else None,
            account_exists=user is not None,
        )


class AdminPaymentSummary(BaseModel):
    id: uuid.UUID
    provider: str
    provider_order_id: str
    provider_payment_id: str | None = None
    provider_refund_id: str | None = None
    amount: Decimal
    currency: str
    status: PaymentStatus
    signature_verified: bool
    method: str | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    paid_at: datetime | None = None
    failed_at: datetime | None = None
    refunded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, payment) -> "AdminPaymentSummary":
        return cls(
            id=payment.id,
            provider=payment.provider,
            provider_order_id=payment.provider_order_id,
            provider_payment_id=payment.provider_payment_id,
            provider_refund_id=payment.provider_refund_id,
            amount=payment.amount,
            currency=payment.currency,
            status=payment.status,
            signature_verified=payment.signature_verified,
            method=payment.method,
            failure_code=payment.failure_code,
            failure_reason=payment.failure_reason,
            paid_at=payment.paid_at,
            failed_at=payment.failed_at,
            refunded_at=payment.refunded_at,
            created_at=payment.created_at,
            updated_at=payment.updated_at,
        )


class AllowedTransitionsOut(BaseModel):
    order_id: uuid.UUID
    status: OrderStatus
    allowed: list[OrderStatus] = Field(default_factory=list)
    can_cancel: bool = False


class AdminOrderDetail(BaseModel):
    order: OrderOut
    customer: AdminCustomerOut
    payment: AdminPaymentSummary | None = None
    status_history: list[OrderStatusHistoryOut] = Field(default_factory=list)
    allowed_transitions: AllowedTransitionsOut


class AdminRefundIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    note: str | None = Field(default=None, max_length=500)


class AdminOrderStats(BaseModel):
    total_orders: int = 0
    status_counts: dict[str, int] = Field(default_factory=dict)
    payment_status_counts: dict[str, int] = Field(default_factory=dict)
    payment_method_counts: dict[str, int] = Field(default_factory=dict)
    total_revenue: Decimal = Decimal("0.00")
    paid_revenue: Decimal = Decimal("0.00")
    outstanding_revenue: Decimal = Decimal("0.00")
    pending_orders: int = 0
    cancelled_orders: int = 0


class AdminInvoiceLine(BaseModel):
    product_name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class AdminInvoiceTotals(BaseModel):
    subtotal: Decimal
    delivery_charge: Decimal
    discount: Decimal
    total: Decimal


class AdminInvoice(BaseModel):
    invoice_number: str
    issued_at: datetime
    order_id: uuid.UUID
    status: OrderStatus
    payment_status: PaymentStatus
    payment_method: PaymentMethod
    seller_name: str = SELLER_NAME
    seller_address: str = SELLER_ADDRESS
    seller_email: str = SELLER_EMAIL
    seller_phone: str = SELLER_PHONE
    billing_name: str
    billing_email: str
    billing_phone: str
    shipping_address: ShippingAddressOut
    lines: list[AdminInvoiceLine] = Field(default_factory=list)
    totals: AdminInvoiceTotals

    @classmethod
    def from_order(cls, order, *, issued_at: datetime | None = None) -> "AdminInvoice":
        stamp = issued_at or datetime.now(order.created_at.tzinfo)
        return cls(
            invoice_number=f"INV-{stamp:%Y%m%d}-{str(order.id).replace('-', '')[:10].upper()}",
            issued_at=stamp,
            order_id=order.id,
            status=order.status,
            payment_status=order.payment_status,
            payment_method=order.payment_method,
            billing_name=order.customer_name,
            billing_email=order.customer_email,
            billing_phone=order.customer_phone,
            shipping_address=ShippingAddressOut.from_entity(order),
            lines=[
                AdminInvoiceLine(
                    product_name=item.product_name,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    line_total=item.line_total,
                )
                for item in order.items
            ],
            totals=AdminInvoiceTotals(
                subtotal=order.subtotal,
                delivery_charge=order.delivery_charge,
                discount=order.discount,
                total=order.total,
            ),
        )


class AdminOrderExportRow(BaseModel):
    order_id: uuid.UUID
    invoice_number: str
    placed_at: datetime
    status: OrderStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    customer_name: str
    customer_email: str
    customer_phone: str
    address: str
    item_count: int
    line_count: int
    subtotal: Decimal
    delivery_charge: Decimal
    discount: Decimal
    total: Decimal

    @classmethod
    def from_order(cls, order, *, placed_at: datetime | None = None) -> "AdminOrderExportRow":
        stamp = placed_at or order.created_at
        return cls(
            order_id=order.id,
            invoice_number=f"INV-{stamp:%Y%m%d}-{str(order.id).replace('-', '')[:10].upper()}",
            placed_at=stamp,
            status=order.status,
            payment_method=order.payment_method,
            payment_status=order.payment_status,
            customer_name=order.customer_name,
            customer_email=order.customer_email,
            customer_phone=order.customer_phone,
            address=order.address_display,
            item_count=order.item_count,
            line_count=order.line_count,
            subtotal=order.subtotal,
            delivery_charge=order.delivery_charge,
            discount=order.discount,
            total=order.total,
        )


__all__ = [
    "AdminCustomerOut",
    "AdminInvoice",
    "AdminOrderDetail",
    "AdminOrderExportRow",
    "AdminOrderStats",
    "AdminPaymentSummary",
    "AdminRefundIn",
    "AllowedTransitionsOut",
    "OrderStatusHistoryOut",
]
