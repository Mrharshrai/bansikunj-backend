"""Order business logic.

Placing an order is the one operation in this shop that moves money, so the
rules are all here rather than spread across the endpoint and the model:

* **Nothing about an order is priced by the client.** The request carries
  product ids and quantities; every price comes from the catalogue row, and the
  delivery charge comes from configuration.
* **Stock is decremented under a row lock.** The product rows are locked
  ``FOR UPDATE`` before availability is checked, so two people checking out the
  last item cannot both succeed.
* **An order is a snapshot, a cart is a view.** Cart lines price live and change
  when the catalogue does; order lines store the price that was charged. That
  asymmetry is deliberate and is why ``OrderItem`` carries ``unit_price``.
* **Cancellation returns the stock**, exactly once, and only from a status that
  was still holding it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import Settings, get_settings
from ..core.exceptions import ConflictError, NotFoundError, ValidationError
from ..core.logging import get_logger
from ..models.coupon import Coupon
from ..models.inventory_movement import InventoryMovementType, InventoryReason
from ..models.order import (
    ALLOWED_TRANSITIONS,
    CANCELLABLE_STATUSES,
    STOCK_HELD_STATUSES,
    Order,
    OrderItem,
    OrderStatus,
    PaymentMethod,
)
from ..models.payment import PaymentStatus
from ..models.product import Product
from ..models.user import User
from ..repositories.cart_repository import CartRepository
from ..repositories.coupon_repository import CouponRepository
from ..repositories.inventory_repository import InventoryRepository
from ..repositories.order_repository import OrderRepository
from ..repositories.payment_repository import PaymentRepository
from ..repositories.user_repository import UserRepository
from ..schemas.order import OrderCreate
from ..services.pricing_service import (
    CouponDiscountResult,
    OrderTotals,
    PricingService,
    compute_totals,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class _RequestedLine:
    product_id: uuid.UUID
    quantity: int


class OrderService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
        coupon_repository: CouponRepository | None = None,
        pricing_service: PricingService | None = None,
    ) -> None:
        self.session = session
        self.orders = OrderRepository(session)
        self.carts = CartRepository(session)
        self.inventory = InventoryRepository(session)
        self.coupons = coupon_repository or CouponRepository(session)
        self.pricing = pricing_service or PricingService(
            session, coupon_repository=self.coupons, settings=settings
        )
        self.settings = settings or get_settings()

    # -------------------------------------------------------------------- read
    async def list_for_user(
        self, user_id: uuid.UUID, *, page: int = 1, limit: int = 20
    ) -> tuple[list[Order], int]:
        total = await self.orders.count_for_user(user_id)
        rows = await self.orders.list_for_user(user_id, limit=limit, offset=(page - 1) * limit)
        return rows, total

    async def list_all(
        self,
        *,
        status: OrderStatus | None = None,
        payment_status: PaymentStatus | None = None,
        payment_method: PaymentMethod | None = None,
        q: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        page: int = 1,
        limit: int = 20,
    ) -> tuple[list[Order], int]:
        filters = {
            "status": status,
            "payment_status": payment_status,
            "payment_method": payment_method,
            "q": q,
            "date_from": date_from,
            "date_to": date_to,
        }
        total = await self.orders.count_all(**filters)
        rows = await self.orders.list_all(
            **filters, limit=limit, offset=(page - 1) * limit
        )
        return rows, total

    async def stats(self) -> dict[str, object]:
        status_rows = await self.session.execute(
            select(Order.status, func.count(), func.coalesce(func.sum(Order.total), 0))
            .group_by(Order.status)
        )
        payment_rows = await self.session.execute(
            select(Order.payment_status, func.count(), func.coalesce(func.sum(Order.total), 0))
            .group_by(Order.payment_status)
        )
        method_rows = await self.session.execute(
            select(Order.payment_method, func.count()).group_by(Order.payment_method)
        )
        total_orders_row = await self.session.execute(select(func.count()).select_from(Order))
        active_revenue_row = await self.session.execute(
            select(func.coalesce(func.sum(Order.total), 0)).where(
                Order.status != OrderStatus.CANCELLED,
                Order.payment_status != PaymentStatus.REFUNDED,
            )
        )
        paid_revenue_row = await self.session.execute(
            select(func.coalesce(func.sum(Order.total), 0)).where(
                Order.payment_status.in_([PaymentStatus.PAID, PaymentStatus.REFUNDED])
            )
        )
        status_counts: dict[str, int] = {}
        payment_status_counts: dict[str, int] = {}
        payment_method_counts: dict[str, int] = {}
        for status_value, count, _revenue in status_rows.all():
            status_counts[status_value.value] = int(count)
        for payment_value, count, _revenue in payment_rows.all():
            payment_status_counts[payment_value.value] = int(count)
        for method_value, count in method_rows.all():
            payment_method_counts[method_value.value] = int(count)
        total_revenue = Decimal(str(active_revenue_row.scalar_one()))
        paid_revenue = Decimal(str(paid_revenue_row.scalar_one()))
        return {
            "total_orders": int(total_orders_row.scalar_one()),
            "status_counts": status_counts,
            "payment_status_counts": payment_status_counts,
            "payment_method_counts": payment_method_counts,
            "total_revenue": total_revenue.quantize(Decimal("0.01")),
            "paid_revenue": paid_revenue.quantize(Decimal("0.01")),
            "outstanding_revenue": (total_revenue - paid_revenue).quantize(Decimal("0.01")),
            "pending_orders": status_counts.get(OrderStatus.PENDING.value, 0),
            "cancelled_orders": status_counts.get(OrderStatus.CANCELLED.value, 0),
        }

    async def admin_detail(
        self, order_id: uuid.UUID
    ) -> tuple[Order, list, object | None, object | None]:
        order = await self.get_any(order_id)
        history = await self.orders.status_history(order_id)
        payment = await PaymentRepository(self.session).get_by_order_id(order_id)
        user = await UserRepository(self.session).get_by_id(order.user_id)
        return order, history, payment, user

    async def allowed_transitions(self, order: Order) -> list[OrderStatus]:
        return sorted(
            ALLOWED_TRANSITIONS.get(order.status, frozenset()),
            key=lambda status: status.value,
        )

    async def get(self, user_id: uuid.UUID, order_id: uuid.UUID) -> Order:
        """One of the caller's own orders.

        Scoped by owner, so another customer's order id is a 404 rather than a
        403 -- a 403 would confirm that the order exists.
        """
        order = await self.orders.get_by_id(user_id, order_id)
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        return order

    async def get_any(self, order_id: uuid.UUID) -> Order:
        """Fetch any order for administrative reads."""
        order = await self.orders.get_any_by_id(order_id)
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        return order

    # ------------------------------------------------------------------- write
    async def place(self, user: User, payload: OrderCreate) -> Order:
        """Create an order, decrement stock, and consume the purchased lines.

        Everything happens in the caller's transaction, which ``get_db``
        commits only if this returns without raising. A failure part-way
        through therefore leaves neither an order nor a decremented stock
        level -- there is no window in which one exists without the other.
        """
        lines = await self._resolve_lines(user.id, payload)
        self._assert_line_limits(lines)

        products = await self._lock_purchasable_products(lines)
        priced = self._price_lines(lines, products)

        #: (product_id, category_id, line_total) per line -- category_id is a
        #: column on the locked product row, so no relationship needs loading.
        priced_lines = [
            (
                line.product_id,
                products[line.product_id].category_id,
                line.unit_price * line.quantity,
            )
            for line in priced
        ]

        subtotal = sum((line_total for _p, _c, line_total in priced_lines), Decimal("0.00"))

        #: Never trust a client-supplied discount or total. The coupon is
        #: validated under a row lock and the discount is computed here.
        discount_result: CouponDiscountResult = await self.pricing.order_totals(
            subtotal=subtotal,
            lines=priced_lines,
            coupon_code=payload.coupon_code,
            user=user,
        )
        totals = compute_totals(
            subtotal,
            delivery_charge=self.settings.DELIVERY_CHARGE,
            free_delivery_threshold=self.settings.FREE_DELIVERY_THRESHOLD,
            discount=discount_result.discount_amount,
        )

        order = Order(
            user_id=user.id,
            status=OrderStatus.PENDING,
            payment_method=payload.payment_method,
            payment_status=(
                PaymentStatus.NOT_REQUIRED
                if payload.payment_method is PaymentMethod.COD
                else PaymentStatus.NOT_STARTED
            ),
            customer_name=payload.name,
            customer_email=str(payload.email),
            customer_phone=payload.phone,
            address_line1=payload.address.line1,
            address_line2=payload.address.line2,
            city=payload.address.city,
            state=payload.address.state,
            pincode=payload.address.pincode,
            country=payload.address.country,
            coupon_id=discount_result.coupon.id if discount_result.coupon is not None else None,
            coupon_code=(
                payload.coupon_code.strip().upper()
                if discount_result.applied and payload.coupon_code
                else None
            ),
            subtotal=totals.subtotal,
            delivery_charge=totals.delivery_charge,
            discount=totals.discount,
            total=totals.total,
        )
        stock_changes: list[tuple[Product, int, int]] = []
        for line in priced:
            order.items.append(
                OrderItem(
                    product_id=line.product_id,
                    # Snapshots: what was charged, not what the catalogue says
                    # today.
                    product_name=line.product_name,
                    unit_price=line.unit_price,
                    quantity=line.quantity,
                    line_total=(line.unit_price * line.quantity),
                )
            )
            product = products[line.product_id]
            previous = product.stock_quantity
            product.stock_quantity -= line.quantity
            stock_changes.append((product, previous, line.quantity))

        await self.orders.create(order)
        await self.orders.record_status(
            order,
            to_status=OrderStatus.PENDING,
            changed_by=user.id,
            note="Order placed",
        )
        if discount_result.applied and discount_result.coupon is not None:
            await self.coupons.record_usage(
                coupon_id=discount_result.coupon.id,
                user_id=user.id,
                order_id=order.id,
                discount_amount=discount_result.discount_amount,
            )
        for product, previous, quantity in stock_changes:
            await self.inventory.record(
                product=product,
                movement_type=InventoryMovementType.SALE,
                reason=InventoryReason.SALE,
                previous_quantity=previous,
                new_quantity=previous - quantity,
                performed_by=user,
                reference_type="order",
                reference_id=str(order.id),
            )
        await self._consume_cart_lines(user.id, [line.product_id for line in priced])

        logger.info(
            "order.placed",
            order_id=str(order.id),
            user_id=str(user.id),
            lines=len(priced),
            items=sum(line.quantity for line in priced),
            subtotal=str(totals.subtotal),
            total=str(totals.total),
            payment_method=payload.payment_method.value,
        )
        return await self.orders.reload(order)

    async def cancel(
        self,
        user: User | uuid.UUID,
        order_id: uuid.UUID,
        *,
        note: str | None = None,
    ) -> Order:
        """Cancel one of the caller's orders and return its stock.

        Stock is only returned if the order was still holding it, so cancelling
        an already-cancelled order cannot inflate the catalogue -- the status
        check happens first and a terminal status is a 409.

        A captured online payment is a 409 as well: the money has to be refunded
        first (see ``PaymentService.refund``), and that path re-enters here
        after the provider has accepted the refund.
        """
        user_id = user.id if isinstance(user, User) else user
        order = await self.orders.get_by_id(user_id, order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        if order.payment_status is PaymentStatus.PAID:
            raise ConflictError(
                "A paid order must be refunded before it can be cancelled",
                error_code="paid_order_requires_refund",
            )
        if order.status not in CANCELLABLE_STATUSES:
            raise ConflictError(
                f"An order that is {order.status.value} can no longer be cancelled",
                error_code="order_not_cancellable",
                details={"status": order.status.value},
            )
        self.assert_transition(order.status, OrderStatus.CANCELLED)

        if order.status in STOCK_HELD_STATUSES:
            await self._release_stock(
                order,
                performed_by=user if isinstance(user, User) else None,
                performed_by_id=user_id,
            )

        previous = order.status
        await self.orders.set_status(
            order,
            OrderStatus.CANCELLED,
            changed_by=user_id,
            note=note or "Cancelled by customer",
        )
        logger.info(
            "order.cancelled",
            order_id=str(order.id),
            user_id=str(user_id),
            previous_status=previous.value,
        )
        return await self.orders.reload(order)

    async def confirm_delivery(
        self, user_id: uuid.UUID, order_id: uuid.UUID
    ) -> Order:
        """Let a customer confirm that the order arrived.

        This is the trigger for verified-buyer reviews, so it is scoped to the
        owner and only accepted once fulfilment has reached ``confirmed``.
        Confirming an already-delivered order is a no-op so a double-click is
        harmless rather than a 409.
        """
        order = await self.orders.get_by_id(user_id, order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        if order.status is OrderStatus.DELIVERED:
            return order
        if order.status is OrderStatus.CANCELLED:
            raise ConflictError(
                "A cancelled order cannot be marked as delivered",
                error_code="order_not_deliverable",
                details={"status": order.status.value},
            )
        return await self.advance(
            order,
            OrderStatus.DELIVERED,
            changed_by=user_id,
            note="Delivery confirmed by customer",
        )

    async def advance(
        self,
        order: Order,
        target: OrderStatus,
        *,
        changed_by: uuid.UUID | None = None,
        note: str | None = None,
    ) -> Order:
        """Move an order to ``target``, validating the transition.

        Used by the customer cancellation path and by the admin status endpoint.
        The transition table is enforced here rather than in the endpoint so that
        no caller can bypass it. Cancelling via this path releases held stock
        when appropriate.
        """
        self.assert_transition(order.status, target)
        previous = order.status

        if target is OrderStatus.CANCELLED and previous in STOCK_HELD_STATUSES:
            await self._release_stock(order, performed_by_id=changed_by)

        await self.orders.set_status(order, target, changed_by=changed_by, note=note)
        logger.info(
            "order.status_changed",
            order_id=str(order.id),
            previous_status=previous.value,
            status=target.value,
        )
        return await self.orders.reload(order)

    async def admin_update_status(
        self, order_id: uuid.UUID, target: OrderStatus, *, changed_by: uuid.UUID, note: str | None = None
    ) -> Order:
        """Administrative status transition for any order."""
        order = await self.orders.get_any_by_id(order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        if target is OrderStatus.CANCELLED and order.payment_status is PaymentStatus.PAID:
            raise ConflictError(
                "A paid order must be refunded before it can be cancelled",
                error_code="paid_order_requires_refund",
            )
        return await self.advance(order, target, changed_by=changed_by, note=note)

    # ------------------------------------------------------------ status rules
    @staticmethod
    def assert_transition(current: OrderStatus, target: OrderStatus) -> None:
        """Reject an illegal status move with a 409.

        Terminal states (delivered, cancelled) have no outgoing transitions, and
        an order can never move backwards.
        """
        if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
            raise ConflictError(
                f"An order cannot move from {current.value} to {target.value}",
                error_code="invalid_status_transition",
                details={
                    "current_status": current.value,
                    "requested_status": target.value,
                    "allowed": sorted(
                        status.value for status in ALLOWED_TRANSITIONS.get(current, frozenset())
                    ),
                },
            )

    # --------------------------------------------------------------- internals
    async def _resolve_lines(
        self, user_id: uuid.UUID, payload: OrderCreate
    ) -> list[_RequestedLine]:
        """Decide which lines to buy: the request's, or the server cart's.

        When the client sends ``items`` it is the list to buy -- the frontend
        treats ``localStorage`` as authoritative, so the request and the server
        cart can legitimately differ. Either way the *prices* come from the
        catalogue, not from whichever list was chosen.
        """
        if payload.items is None:
            cart_items = await self.carts.list_for_user(user_id)
            if not cart_items:
                raise ConflictError(
                    "Your cart is empty", error_code="cart_empty"
                )
            return [
                _RequestedLine(product_id=item.product_id, quantity=item.quantity)
                for item in cart_items
            ]
        return [
            _RequestedLine(product_id=line.product_id, quantity=line.quantity)
            for line in payload.items
        ]

    def _assert_line_limits(self, lines: list[_RequestedLine]) -> None:
        """Bound the size of an order before any row is written."""
        if len(lines) > self.settings.MAX_ORDER_LINES:
            raise ValidationError(
                f"An order may contain at most {self.settings.MAX_ORDER_LINES} distinct products",
                error_code="order_too_many_lines",
                details={"lines": len(lines), "maximum": self.settings.MAX_ORDER_LINES},
            )
        total_items = sum(line.quantity for line in lines)
        if total_items > self.settings.MAX_ORDER_ITEMS:
            raise ValidationError(
                f"An order may contain at most {self.settings.MAX_ORDER_ITEMS} items",
                error_code="order_too_many_items",
                details={"items": total_items, "maximum": self.settings.MAX_ORDER_ITEMS},
            )

    async def _lock_purchasable_products(
        self, lines: list[_RequestedLine]
    ) -> dict[uuid.UUID, Product]:
        """Lock the product rows and check they are actually purchasable.

        The lock is taken before the availability check so the check and the
        later decrement cannot be interleaved with another order's.
        """
        products = await self.orders.lock_products([line.product_id for line in lines])
        for line in lines:
            if line.product_id not in products:
                raise NotFoundError("Product not found", error_code="product_not_found")
            if not products[line.product_id].is_active:
                # Same 404 as a missing product: a delisted product must not be
                # discoverable through checkout.
                raise NotFoundError("Product not found", error_code="product_not_found")
        return products

    def _price_lines(
        self, lines: list[_RequestedLine], products: dict[uuid.UUID, Product]
    ) -> list[OrderItem]:
        """Price each line from the catalogue, refusing to oversell.

        This reads ``stock_quantity`` from rows that are already locked, so the
        value it compares against cannot change before the commit.
        """
        priced: list[OrderItem] = []
        for line in lines:
            product = products[line.product_id]
            if line.quantity > product.stock_quantity:
                raise ConflictError(
                    f"Only {product.stock_quantity} of {product.name} left in stock",
                    error_code="insufficient_stock",
                    details={
                        "product_id": str(product.id),
                        "product_name": product.name,
                        "requested": line.quantity,
                        "available": product.stock_quantity,
                    },
                )
            priced.append(
                OrderItem(
                    product_id=product.id,
                    product_name=product.name,
                    unit_price=product.price,
                    quantity=line.quantity,
                    line_total=product.price * line.quantity,
                )
            )
        return priced

    async def _release_stock(
        self,
        order: Order,
        *,
        performed_by: User | None = None,
        performed_by_id: uuid.UUID | None = None,
    ) -> None:
        """Return the ordered quantities to the catalogue, exactly once.

        Adjacent to the quantity change, each restored line writes a
        ``cancellation`` ledger row. The caller has already established that the
        order was holding stock, so this method cannot run twice for one order.
        """
        products = await self.orders.lock_products([item.product_id for item in order.items])
        actor = performed_by
        if actor is None and performed_by_id is not None:
            actor = await UserRepository(self.session).get_by_id(performed_by_id)
        for item in order.items:
            product = products.get(item.product_id)
            if product is not None:
                previous = product.stock_quantity
                product.stock_quantity += item.quantity
                await self.inventory.record(
                    product=product,
                    movement_type=InventoryMovementType.CANCELLATION,
                    reason=InventoryReason.CANCELLATION,
                    previous_quantity=previous,
                    new_quantity=previous + item.quantity,
                    performed_by=actor,
                    performed_by_id=performed_by_id,
                    note=f"Order {order.id} cancelled",
                    reference_type="order",
                    reference_id=str(order.id),
                )
        await self.session.flush()

    async def _consume_cart_lines(
        self, user_id: uuid.UUID, product_ids: list[uuid.UUID]
    ) -> None:
        """Remove the purchased lines from the server cart.

        Placing an order consumes the items it bought. Removing exactly the
        ordered products (rather than emptying the cart) means a shopper who
        ordered one of two things keeps the other.
        """
        for product_id in product_ids:
            await self.carts.delete_by_product_id(user_id, product_id)


__all__ = ["OrderService", "OrderTotals", "compute_totals"]
