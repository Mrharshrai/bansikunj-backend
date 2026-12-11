from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.payments import get_payment_gateway
from app.core.config import get_settings
from app.main import app
from app.models.category import Category
from app.models.inventory_movement import InventoryMovement
from app.models.order import Order, OrderStatus
from app.models.product import Product
from app.models.user import Role, User
from app.schemas.order import OrderCreate, ShippingAddressIn
from app.services.order_service import OrderService
from tests.conftest import _make_user, auth_header_for, make_category, make_product
from tests.test_orders import (
    ADDRESS,
    ORDERS,
    advance,
    data,
    history_rows,
    order_body,
    stock_of,
)
from tests.test_payments import (
    FakeGateway,
    paid_payment,
    payment_settings,
    seed_product as payment_seed_product,
)

pytestmark = pytest.mark.asyncio

ADMIN_ORDERS = "/api/v1/orders/admin"
ADMIN_REFUNDS = "/api/v1/payments/admin/orders"


async def place(
    client: AsyncClient,
    headers: dict[str, str],
    product,
    *,
    quantity: int = 1,
    **overrides,
) -> str:
    payload = order_body(
        items=[{"product_id": str(product.id), "quantity": quantity}],
        **overrides,
    )
    response = await client.post(ORDERS, json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return data(response)["id"]


@pytest_asyncio.fixture
async def gateway() -> FakeGateway:
    return FakeGateway()


@pytest_asyncio.fixture
async def payment_client(client: AsyncClient, gateway: FakeGateway) -> AsyncClient:
    app.dependency_overrides[get_settings] = lambda: payment_settings()
    app.dependency_overrides[get_payment_gateway] = lambda: gateway
    return client


@pytest_asyncio.fixture
async def order_manager_headers(
    client: AsyncClient, session: AsyncSession
) -> dict[str, str]:
    user = await _make_user(session, role=Role.ORDER_MANAGER, full_name="Order Manager")
    return await auth_header_for(client, user)


@pytest_asyncio.fixture
async def staff_headers(client: AsyncClient, session: AsyncSession) -> dict[str, str]:
    user = await _make_user(session, role=Role.STAFF, full_name="Read Only Staff")
    return await auth_header_for(client, user)


async def order_rows(session: AsyncSession, order_id: uuid.UUID) -> Order:
    result = await session.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one()


class TestAccess:
    async def test_customer_cannot_use_admin_endpoints(
        self, client: AsyncClient, customer_headers: dict[str, str]
    ):
        response = await client.get(f"{ADMIN_ORDERS}/all", headers=customer_headers)
        assert response.status_code == 403
        assert response.json()["error_code"] == "insufficient_role"

    async def test_read_only_admin_cannot_change_status(
        self,
        client: AsyncClient,
        session: AsyncSession,
        staff_headers: dict[str, str],
        customer_headers: dict[str, str],
    ):
        product = await make_product(session, stock_quantity=10)
        order_id = await place(client, customer_headers, product)

        response = await client.patch(
            f"{ADMIN_ORDERS}/{order_id}/status",
            json={"status": "confirmed"},
            headers=staff_headers,
        )
        assert response.status_code == 403
        assert response.json()["error_code"] == "insufficient_role"

    async def test_read_only_admin_can_view_orders(
        self, client: AsyncClient, staff_headers: dict[str, str]
    ):
        response = await client.get(f"{ADMIN_ORDERS}/all", headers=staff_headers)
        assert response.status_code == 200, response.text
        assert data(response)["orders"] == []


class TestListing:
    async def test_list_filters_by_status_payment_and_query(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        order_manager_headers: dict[str, str],
    ):
        category = await make_category(session, slug="admin-filter-cakes")
        first = await make_product(
            session, category, name="Filter Brownie", stock_quantity=20
        )
        second = await make_product(
            session, category, name="Filter Tart", stock_quantity=20
        )
        first_id = uuid.UUID(await place(client, customer_headers, first))
        await place(client, customer_headers, second, name="Different Customer")

        order = await order_rows(session, first_id)
        await advance(session, order, OrderStatus.CONFIRMED)

        all_body = data(
            await client.get(f"{ADMIN_ORDERS}/all", headers=order_manager_headers)
        )
        assert all_body["total"] == 2

        status_body = data(
            await client.get(
                f"{ADMIN_ORDERS}/all?status=confirmed",
                headers=order_manager_headers,
            )
        )
        assert status_body["total"] == 1
        assert status_body["orders"][0]["id"] == str(first_id)

        payment_body = data(
            await client.get(
                f"{ADMIN_ORDERS}/all?payment_status=not_required&payment_method=cod",
                headers=order_manager_headers,
            )
        )
        assert payment_body["total"] == 2

        search_body = data(
            await client.get(
                f"{ADMIN_ORDERS}/all?q=filter%20brownie",
                headers=order_manager_headers,
            )
        )
        assert search_body["total"] == 1
        assert search_body["orders"][0]["id"] == str(first_id)

    async def test_pagination_and_date_range(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        order_manager_headers: dict[str, str],
    ):
        product = await make_product(session, stock_quantity=20)
        for _ in range(3):
            await place(client, customer_headers, product)

        page = data(
            await client.get(
                f"{ADMIN_ORDERS}/all?page=2&limit=2",
                headers=order_manager_headers,
            )
        )
        assert page["total"] == 3
        assert page["pages"] == 2
        assert len(page["orders"]) == 1

        future = data(
            await client.get(
                f"{ADMIN_ORDERS}/all?date_from=2099-01-01T00:00:00Z",
                headers=order_manager_headers,
            )
        )
        assert future["total"] == 0

    async def test_stats_detail_invoice_export_and_transitions(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        order_manager_headers: dict[str, str],
    ):
        product = await make_product(
            session, name="Invoice Brownie", price=Decimal("250.00"), stock_quantity=10
        )
        order_id = await place(client, customer_headers, product, quantity=2)

        stats = data(
            await client.get(f"{ADMIN_ORDERS}/stats", headers=order_manager_headers)
        )
        assert stats["total_orders"] == 1
        assert stats["status_counts"]["pending"] == 1
        assert Decimal(stats["total_revenue"]) == Decimal("500.00")

        detail = data(
            await client.get(
                f"{ADMIN_ORDERS}/{order_id}", headers=order_manager_headers
            )
        )
        assert detail["order"]["id"] == order_id
        assert detail["customer"]["account_exists"] is True
        assert detail["payment"] is None
        assert [entry["to_status"] for entry in detail["status_history"]] == ["pending"]
        assert detail["allowed_transitions"]["allowed"] == ["confirmed", "cancelled"]
        assert detail["allowed_transitions"]["can_cancel"] is True

        transitions = data(
            await client.get(
                f"{ADMIN_ORDERS}/{order_id}/transitions",
                headers=order_manager_headers,
            )
        )
        assert transitions["allowed"] == ["confirmed", "cancelled"]

        invoice = data(
            await client.get(
                f"{ADMIN_ORDERS}/{order_id}/invoice",
                headers=order_manager_headers,
            )
        )
        assert invoice["order_id"] == order_id
        assert invoice["invoice_number"].startswith("INV-")
        assert invoice["billing_name"] == "Asha Menon"
        assert Decimal(invoice["totals"]["total"]) == Decimal("500.00")
        assert invoice["lines"][0]["product_name"] == "Invoice Brownie"

        exported = await client.get(
            f"{ADMIN_ORDERS}/export", headers=order_manager_headers
        )
        assert exported.status_code == 200
        assert "text/csv" in exported.headers["content-type"]
        assert "order_id" in exported.text
        assert order_id in exported.text


class TestWorkflow:
    async def test_status_changes_follow_the_state_machine(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        order_manager_headers: dict[str, str],
    ):
        product = await make_product(session, stock_quantity=10)
        order_id = await place(client, customer_headers, product)

        illegal = await client.patch(
            f"{ADMIN_ORDERS}/{order_id}/status",
            json={"status": "delivered", "note": "skip"},
            headers=order_manager_headers,
        )
        assert illegal.status_code == 409
        assert illegal.json()["error_code"] == "invalid_status_transition"

        for target in ("confirmed", "shipped", "delivered"):
            response = await client.patch(
                f"{ADMIN_ORDERS}/{order_id}/status",
                json={"status": target, "note": "admin progression"},
                headers=order_manager_headers,
            )
            assert response.status_code == 200, response.text

        history = await history_rows(session, uuid.UUID(order_id))
        assert [entry.to_status for entry in history] == [
            OrderStatus.PENDING,
            OrderStatus.CONFIRMED,
            OrderStatus.SHIPPED,
            OrderStatus.DELIVERED,
        ]
        assert history[-1].changed_by_id is not None

    async def test_admin_cancel_releases_stock_once(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        order_manager_headers: dict[str, str],
    ):
        product = await make_product(session, stock_quantity=10)
        order_id = await place(client, customer_headers, product, quantity=3)
        assert await stock_of(session, product) == 7

        first = await client.post(
            f"{ADMIN_ORDERS}/{order_id}/cancel", headers=order_manager_headers
        )
        assert first.status_code == 200, first.text
        assert data(first)["status"] == "cancelled"
        assert await stock_of(session, product) == 10

        second = await client.post(
            f"{ADMIN_ORDERS}/{order_id}/cancel", headers=order_manager_headers
        )
        assert second.status_code == 409
        assert await stock_of(session, product) == 10

    async def test_paid_order_requires_admin_refund(
        self,
        payment_client: AsyncClient,
        session: AsyncSession,
        customer_headers: dict[str, str],
        admin_headers: dict[str, str],
        gateway: FakeGateway,
    ):
        product = await payment_seed_product(
            session, name="Refund Cookie", stock_quantity=10
        )
        order, _result = await paid_payment(
            payment_client, customer_headers, product, payment_id="pay_admin_1"
        )
        order_id = order["id"]
        assert await stock_of(session, product) == 9

        blocked = await payment_client.post(
            f"{ADMIN_ORDERS}/{order_id}/cancel", headers=admin_headers
        )
        assert blocked.status_code == 409
        assert blocked.json()["error_code"] == "paid_order_requires_refund"

        refund = await payment_client.post(
            f"{ADMIN_REFUNDS}/{order_id}/refund",
            json={"note": "Customer requested cancellation"},
            headers=admin_headers,
        )
        assert refund.status_code == 200, refund.text
        refund_body = data(refund)
        assert refund_body["order"]["status"] == "cancelled"
        assert refund_body["payment"]["status"] == "refunded"
        assert len(gateway.refunds) == 1
        assert gateway.refunds[0]["notes"]["reason"] == "admin_refund"
        assert await stock_of(session, product) == 10

        repeat = await payment_client.post(
            f"{ADMIN_REFUNDS}/{order_id}/refund",
            json={},
            headers=admin_headers,
        )
        assert repeat.status_code == 200, repeat.text
        assert len(gateway.refunds) == 1
        assert await stock_of(session, product) == 10


async def test_concurrent_admin_cancel_releases_stock_once(engine):
    async with AsyncSession(bind=engine, expire_on_commit=False) as session:
        category = await make_category(session, slug="concurrent-admin-cancel")
        product = await make_product(
            session, category, name="Concurrent Cookie", stock_quantity=10
        )
        actor = await _make_user(session, role=Role.ADMIN, full_name="Concurrent Admin")
        customer = await _make_user(session, full_name="Concurrent Customer")
        payload = OrderCreate(
            name="Concurrent Customer",
            email=str(customer.email),
            phone="9876543210",
            address=ShippingAddressIn(**ADDRESS),
            payment_method="cod",
            items=[{"product_id": product.id, "quantity": 3}],
        )
        order = await OrderService(session).place(customer, payload)
        await session.commit()
        product_id, category_id = product.id, category.id
        order_id, actor_id = order.id, actor.id
        customer_id = customer.id

    async def cancel_once() -> object:
        async with AsyncSession(bind=engine, expire_on_commit=False) as session:
            result = await OrderService(session).admin_update_status(
                order_id,
                OrderStatus.CANCELLED,
                changed_by=actor_id,
                note="concurrent cancel",
            )
            await session.commit()
            return result

    try:
        outcomes = await asyncio.gather(cancel_once(), cancel_once(), return_exceptions=True)
        successes = [item for item in outcomes if not isinstance(item, BaseException)]
        conflicts = [
            item
            for item in outcomes
            if isinstance(item, BaseException)
            and getattr(item, "error_code", None)
            in {"invalid_status_transition", "order_not_cancellable"}
        ]
        assert len(successes) == 1
        assert len(conflicts) == 1

        async with AsyncSession(bind=engine) as session:
            assert await session.scalar(
                select(Order.status).where(Order.id == order_id)
            ) is OrderStatus.CANCELLED
            assert await session.scalar(
                select(Product.stock_quantity).where(Product.id == product_id)
            ) == 10
    finally:
        async with AsyncSession(bind=engine) as session:
            await session.execute(
                delete(InventoryMovement).where(
                    InventoryMovement.product_id == product_id
                )
            )
            await session.execute(delete(Order).where(Order.id == order_id))
            await session.execute(delete(User).where(User.id == actor_id))
            await session.execute(delete(User).where(User.id == customer_id))
            await session.execute(delete(Product).where(Product.id == product_id))
            await session.execute(delete(Category).where(Category.id == category_id))
            await session.commit()
