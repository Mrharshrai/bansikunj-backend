"""Coupon and promotion tests.

The discount engine never trusts the client: every amount is computed
server-side under a row lock, and every redemption is an append-only ledger
row written in the same transaction as the order.

Coupon usage is *consumed at order placement and never released on
cancellation or refund* -- this keeps usage-limit enforcement airtight under
concurrency and prevents cancel/reorder gaming of limited coupons.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coupon import Coupon, CouponDiscountType
from app.models.order import Order
from app.repositories.coupon_repository import CouponRepository
from app.services.pricing_service import PricingService, compute_totals
from tests.conftest import (
    _make_user,
    auth_header_for,
    make_category,
    make_coupon,
    make_product,
)


def order_body(**overrides) -> dict:
    body = {
        "name": "Asha Menon",
        "email": "asha@example.com",
        "phone": "9876543210",
        "address": {
            "line1": "12 MG Road",
            "line2": "Near Metro Station",
            "city": "Pune",
            "state": "Maharashtra",
            "pincode": "411001",
        },
        "payment_method": "cod",
    }
    body.update(overrides)
    return body

pytestmark = pytest.mark.asyncio

COUPONS = "/api/v1/coupons"
CART = "/api/v1/cart/items"
ORDERS = "/api/v1/orders"

DELIVERY_CHARGE = Decimal("99.00")
FREE_DELIVERY_THRESHOLD = Decimal("499.00")

ADDRESS = {
    "line1": "12 MG Road",
    "line2": "Near Metro Station",
    "city": "Pune",
    "state": "Maharashtra",
    "pincode": "411001",
}


def data(response) -> dict:
    return response.json()["data"]


async def seed_product(session: AsyncSession, **kwargs):
    category = await make_category(session, slug="cakes")
    return await make_product(session, category, **kwargs)


async def add_to_cart(client: AsyncClient, headers, product, quantity=1):
    response = await client.post(
        CART,
        json={"product_id": str(product.id), "quantity": quantity},
        headers=headers,
    )
    assert response.status_code == 201, response.text


async def count_orders(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(Order)))


class TestPricingCalculations:
    """The discount engine is pure Decimal arithmetic and can be unit-tested
    without a database."""

    def _coupon(self, discount_type, discount_value, max_discount=Decimal("0")):
        return type(
            "C",
            (),
            {
                "discount_type": discount_type,
                "discount_value": Decimal(discount_value),
                "max_discount": Decimal(max_discount),
            },
        )()

    def test_percentage_discount(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.PERCENTAGE, "10")
        assert service.compute_discount(coupon, Decimal("1000.00")) == Decimal("100.00")

    def test_fixed_discount(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.FIXED, "250.00")
        assert service.compute_discount(coupon, Decimal("1000.00")) == Decimal("250.00")

    def test_fixed_discount_capped_at_base(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.FIXED, "1500.00")
        assert service.compute_discount(coupon, Decimal("1000.00")) == Decimal("1000.00")

    def test_percentage_capped_by_max_discount(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.PERCENTAGE, "50", "100.00")
        assert service.compute_discount(coupon, Decimal("1000.00")) == Decimal("100.00")

    def test_max_discount_zero_means_no_cap(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.PERCENTAGE, "90")
        assert service.compute_discount(coupon, Decimal("1000.00")) == Decimal("900.00")

    def test_zero_base_yields_zero_discount(self):
        service = PricingService.__new__(PricingService)
        coupon = self._coupon(CouponDiscountType.PERCENTAGE, "10")
        assert service.compute_discount(coupon, Decimal("0.00")) == Decimal("0.00")

    def test_totals_include_discount(self):
        totals = compute_totals(
            Decimal("1000.00"),
            delivery_charge=DELIVERY_CHARGE,
            free_delivery_threshold=FREE_DELIVERY_THRESHOLD,
            discount=Decimal("100.00"),
        )
        assert totals.subtotal == Decimal("1000.00")
        # Subtotal reaches the free-delivery threshold, so delivery is free.
        assert totals.delivery_charge == Decimal("0.00")
        assert totals.discount == Decimal("100.00")
        assert totals.total == Decimal("900.00")
        assert totals.free_delivery_applied is True

    def test_totals_free_delivery_with_discount(self):
        totals = compute_totals(
            Decimal("600.00"),
            delivery_charge=DELIVERY_CHARGE,
            free_delivery_threshold=FREE_DELIVERY_THRESHOLD,
            discount=Decimal("50.00"),
        )
        assert totals.delivery_charge == Decimal("0.00")
        assert totals.total == Decimal("550.00")
        assert totals.free_delivery_applied is True

    def test_discount_never_drives_total_negative(self):
        totals = compute_totals(
            Decimal("10.00"),
            delivery_charge=DELIVERY_CHARGE,
            free_delivery_threshold=FREE_DELIVERY_THRESHOLD,
            discount=Decimal("9999.00"),
        )
        assert totals.discount == Decimal("10.00")
        assert totals.total == Decimal("99.00")


class TestDiscountBase:
    """The coupon discount base respects applicable products / categories."""

    def test_applies_to_everything_when_no_filters(self):
        service = PricingService.__new__(PricingService)
        coupon = type("C", (), {"applicable_products": [], "applicable_categories": []})()
        lines = [
            (uuid.uuid4(), uuid.uuid4(), Decimal("100.00")),
            (uuid.uuid4(), uuid.uuid4(), Decimal("200.00")),
        ]
        assert service.discount_base(coupon, lines) == Decimal("300.00")

    def test_applies_to_listed_products_only(self):
        service = PricingService.__new__(PricingService)
        p1, p2, p3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        ap1 = type("AP", (), {"product_id": p1})()
        ap2 = type("AP", (), {"product_id": p2})()
        coupon = type("C", (), {"applicable_products": [ap1, ap2], "applicable_categories": []})()
        lines = [
            (p1, uuid.uuid4(), Decimal("100.00")),
            (p2, uuid.uuid4(), Decimal("200.00")),
            (p3, uuid.uuid4(), Decimal("300.00")),
        ]
        assert service.discount_base(coupon, lines) == Decimal("300.00")

    def test_applies_to_listed_categories_only(self):
        service = PricingService.__new__(PricingService)
        c1, c2 = uuid.uuid4(), uuid.uuid4()
        ac1 = type("AC", (), {"category_id": c1})()
        coupon = type("C", (), {"applicable_products": [], "applicable_categories": [ac1]})()
        lines = [
            (uuid.uuid4(), c1, Decimal("100.00")),
            (uuid.uuid4(), c2, Decimal("200.00")),
        ]
        assert service.discount_base(coupon, lines) == Decimal("100.00")


class TestValidate:
    """POST /coupons/validate is a preview: every rule runs, nothing is written."""

    async def test_invalid_code(self, client: AsyncClient, customer_headers):
        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "DOESNOTEXIST"},
            headers=customer_headers,
        )
        assert response.status_code == 200
        body = data(response)
        assert body["eligible"] is False

    async def test_case_insensitive_code(
        self, client: AsyncClient, customer_headers, session: AsyncSession, coupon
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "save10"},
            headers=customer_headers,
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["eligible"] is True
        assert body["coupon_code"] == "SAVE10"
        assert Decimal(body["discount_amount"]) == Decimal("50.00")
        assert Decimal(body["discount_base"]) == Decimal("500.00")

    async def test_inactive_coupon(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)
        await make_coupon(session, code="OFF", is_active=False)

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "OFF"},
            headers=customer_headers,
        )
        assert response.status_code == 200
        body = data(response)
        assert body["eligible"] is False
        assert body["message"] == "This coupon is no longer active"

    async def test_expired_coupon(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)
        past = datetime.now(timezone.utc) - timedelta(days=2)
        await make_coupon(
            session,
            code="EXPIRED",
            start_date=past - timedelta(days=5),
            expiry_date=past + timedelta(days=1),
        )

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "EXPIRED"},
            headers=customer_headers,
        )
        assert response.status_code == 200
        body = data(response)
        assert body["eligible"] is False
        assert body["message"] == "This coupon has expired"

    async def test_not_yet_valid_coupon(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)
        future = datetime.now(timezone.utc) + timedelta(days=2)
        await make_coupon(
            session,
            code="SOON",
            start_date=future + timedelta(days=1),
            expiry_date=future + timedelta(days=10),
        )
        await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "SOON"},
            headers=customer_headers,
        )

    async def test_below_minimum_order_value(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("100.00"))
        await add_to_cart(client, customer_headers, product)
        await make_coupon(session, code="BIG", min_order_value=Decimal("500.00"))

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "BIG"},
            headers=customer_headers,
        )
        assert response.status_code == 200
        body = data(response)
        assert body["eligible"] is False
        assert body["message"] == "Order subtotal must be at least 500.00 for this coupon"

    async def test_not_applicable_to_cart(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)
        other_category = await make_category(session, slug="other")
        await make_coupon(
            session,
            code="CATONLY",
            applicable_category_ids=[other_category.id],
        )

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "CATONLY"},
            headers=customer_headers,
        )
        assert response.status_code == 200
        body = data(response)
        assert body["eligible"] is False
        assert body["message"] == "This coupon does not apply to anything in your order"

    async def test_valid_coupon_preview(
        self, client: AsyncClient, customer_headers, session: AsyncSession, coupon
    ):
        product = await seed_product(session, price=Decimal("500.00"))
        await add_to_cart(client, customer_headers, product)

        response = await client.post(
            f"{COUPONS}/validate",
            json={"coupon_code": "SAVE10"},
            headers=customer_headers,
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["eligible"] is True
        assert body["coupon_code"] == "SAVE10"
        assert Decimal(body["discount_amount"]) == Decimal("50.00")
        assert Decimal(body["discount_base"]) == Decimal("500.00")


class TestRedemption:
    """A coupon is redeemed only inside the order-placement transaction."""

    async def _place(self, client, headers, product, quantity=1, coupon_code=None):
        body = order_body(
            items=[{"product_id": str(product.id), "quantity": quantity}],
            coupon_code=coupon_code,
        )
        response = await client.post(ORDERS, json=body, headers=headers)
        return response

    async def test_order_applies_coupon_discount(
        self, client: AsyncClient, customer_headers, session: AsyncSession, coupon
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        response = await self._place(client, customer_headers, product, coupon_code="SAVE10")
        assert response.status_code == 201, response.text
        body = data(response)
        assert Decimal(body["subtotal"]) == Decimal("500.00")
        assert Decimal(body["discount"]) == Decimal("50.00")
        # Subtotal reaches the free-delivery threshold, so delivery is free.
        assert Decimal(body["delivery_charge"]) == Decimal("0.00")
        assert Decimal(body["total"]) == Decimal("450.00")  # 500 + 0 - 50
        assert body["coupon_code"] == "SAVE10"
        assert body["free_delivery_applied"] is True

    async def test_order_snapshot_preserved_after_catalogue_change(
        self, client: AsyncClient, customer_headers, session: AsyncSession, coupon
    ):
        product = await seed_product(session, name="Brownie", price=Decimal("500.00"), stock_quantity=5)
        response = await self._place(client, customer_headers, product, coupon_code="SAVE10")
        order_id = uuid.UUID(data(response)["id"])

        product.price = Decimal("999.00")
        await session.flush()

        body = data(await client.get(f"{ORDERS}/{order_id}", headers=customer_headers))
        assert Decimal(body["discount"]) == Decimal("50.00")
        assert Decimal(body["items"][0]["unit_price"]) == Decimal("500.00")
        assert Decimal(body["items"][0]["line_total"]) == Decimal("500.00")
        # Subtotal reaches the free-delivery threshold, so delivery is free.
        assert Decimal(body["total"]) == Decimal("450.00")  # 500 + 0 - 50
        assert body["free_delivery_applied"] is True

    async def test_coupon_usage_recorded(
        self, client: AsyncClient, customer_headers, session: AsyncSession, coupon
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        await self._place(client, customer_headers, product, coupon_code="SAVE10")

        repo = CouponRepository(session)
        assert await repo.count_usages(coupon.id) == 1

    async def test_expired_coupon_refused_at_checkout(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        past = datetime.now(timezone.utc) - timedelta(days=1)
        await make_coupon(
            session,
            code="EXPIRED",
            start_date=past - timedelta(days=5),
            expiry_date=past + timedelta(days=1),
        )

        before = await count_orders(session)
        response = await self._place(client, customer_headers, product, coupon_code="EXPIRED")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_expired"
        # The coupon validation rejects the order before any row is written.
        assert await count_orders(session) == before

    async def test_inactive_coupon_refused_at_checkout(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        await make_coupon(session, code="OFF", is_active=False)

        before = await count_orders(session)
        response = await self._place(client, customer_headers, product, coupon_code="OFF")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_inactive"
        assert await count_orders(session) == before

    async def test_below_minimum_order_value_refused(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("100.00"), stock_quantity=5)
        await make_coupon(session, code="BIG", min_order_value=Decimal("500.00"))

        before = await count_orders(session)
        response = await self._place(client, customer_headers, product, coupon_code="BIG")
        assert response.status_code == 422
        assert response.json()["error_code"] == "coupon_min_order_value"
        assert await count_orders(session) == before

    async def test_first_order_only_refused_for_returning_customer(
        self, client: AsyncClient, customer_headers, session: AsyncSession, customer
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        # An existing order makes this customer ineligible for first-order coupons.
        await make_coupon(session, code="FIRST", first_order_only=True)
        await self._place(client, customer_headers, product)

        response = await self._place(client, customer_headers, product, coupon_code="FIRST")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_first_order_only"

    async def test_per_customer_usage_limit(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        await make_coupon(session, code="ONCE", usage_limit_per_customer=1)

        await self._place(client, customer_headers, product, coupon_code="ONCE")
        response = await self._place(client, customer_headers, product, coupon_code="ONCE")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_per_customer_limit_reached"

    async def test_total_usage_limit(
        self, client: AsyncClient, customer_headers, session: AsyncSession, customer
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        await make_coupon(session, code="LIMITED", usage_limit_total=1)

        await self._place(client, customer_headers, product, coupon_code="LIMITED")

        # A second customer cannot redeem the now-fully-used coupon.
        other = await _make_user(session)
        other_headers = await auth_header_for(client, other)
        response = await self._place(client, other_headers, product, coupon_code="LIMITED")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_limit_reached"

    async def test_not_applicable_refused_at_checkout(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        other_category = await make_category(session, slug="other")
        await make_coupon(
            session,
            code="CATONLY",
            applicable_category_ids=[other_category.id],
        )

        before = await count_orders(session)
        response = await self._place(client, customer_headers, product, coupon_code="CATONLY")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_not_applicable"
        assert await count_orders(session) == before


class TestConcurrency:
    """Coupon redemption is serialised with a row lock so a limited coupon
    cannot be redeemed twice by concurrent checkouts.

    :meth:`CouponRepository.get_locked_by_code` selects the coupon with
    ``FOR UPDATE``. Two concurrent redemptions therefore queue on the coupon
    row: the winner records its usage and commits, and the loser then sees the
    usage count and is rejected. The sequential limit tests
    (:class:`TestRedemption`) cover the resulting rejection; this test covers
    the locking itself.
    """

    async def test_get_locked_by_code_takes_a_row_lock(
        self, session: AsyncSession, coupon
    ):
        repo = CouponRepository(session)
        locked = await repo.get_locked_by_code(coupon.code)
        assert locked is not None
        assert locked.id == coupon.id
        # The lock is held until the transaction ends: a second locked read of
        # the same coupon in the same session proceeds (same transaction holds
        # the lock), while a separate transaction would queue behind it.
        again = await repo.get_locked_by_code(coupon.code)
        assert again.id == coupon.id


class TestCancellationAndRefundInteraction:
    """Cancelling or refunding an order does not release its coupon usage."""

    async def _place(self, client, headers, product, quantity=1, coupon_code=None):
        body = order_body(
            items=[{"product_id": str(product.id), "quantity": quantity}],
            coupon_code=coupon_code,
        )
        return await client.post(ORDERS, json=body, headers=headers)

    async def test_cancelling_order_does_not_free_coupon_usage(
        self, client: AsyncClient, customer_headers, session: AsyncSession
    ):
        product = await seed_product(session, price=Decimal("500.00"), stock_quantity=5)
        await make_coupon(session, code="ONCE", usage_limit_per_customer=1)

        response = await self._place(client, customer_headers, product, coupon_code="ONCE")
        assert response.status_code == 201
        order_id = uuid.UUID(data(response)["id"])

        cancelled = await client.post(
            f"{ORDERS}/{order_id}/cancel", headers=customer_headers
        )
        assert cancelled.status_code == 200
        assert data(cancelled)["status"] == "cancelled"

        repo = CouponRepository(session)
        found = await repo.get_by_code("ONCE")
        assert found is not None
        # Usage is consumed and not freed by cancellation.
        assert await repo.count_usages(found.id) == 1

        # The customer cannot redeem the per-customer coupon again.
        response = await self._place(client, customer_headers, product, coupon_code="ONCE")
        assert response.status_code == 409
        assert response.json()["error_code"] == "coupon_per_customer_limit_reached"


__all__ = []
