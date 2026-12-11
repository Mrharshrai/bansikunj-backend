"""Inventory reports, ledger history, and audited stock adjustments."""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory_movement import (
    InventoryMovement,
    InventoryMovementType,
    InventoryReason,
)
from app.models.order import Order, OrderItem, OrderStatus, PaymentMethod
from app.models.payment import PaymentStatus
from tests.conftest import make_category, make_product, product_payload

pytestmark = pytest.mark.asyncio

INVENTORY = "/api/v1/inventory"
ORDERS = "/api/v1/orders"


def data(response) -> dict:
    return response.json()["data"]


async def report_catalogue(session: AsyncSession) -> dict[str, object]:
    category = await make_category(session, name="Inventory Cakes", slug="inventory-cakes")
    gone = await make_product(
        session,
        category,
        name="Gone",
        slug="gone",
        sku="GONE-1",
        price=Decimal("100.00"),
        stock_quantity=0,
    )
    scarce = await make_product(
        session,
        category,
        name="Scarce",
        slug="scarce",
        sku="SCARCE-1",
        price=Decimal("199.00"),
        stock_quantity=3,
    )
    plenty = await make_product(
        session,
        category,
        name="Plenty",
        slug="plenty",
        sku="PLENTY-1",
        price=Decimal("50.00"),
        stock_quantity=20,
    )
    retired = await make_product(
        session,
        category,
        name="Retired",
        slug="retired",
        sku="OLD-1",
        price=Decimal("1000.00"),
        stock_quantity=5,
        is_active=False,
    )
    return {
        "category": category,
        "gone": gone,
        "scarce": scarce,
        "plenty": plenty,
        "retired": retired,
    }


async def make_order(
    session: AsyncSession,
    user,
    product,
    *,
    status: OrderStatus,
    quantity: int,
) -> Order:
    unit_price = product.price
    line_total = unit_price * quantity
    order = Order(
        user_id=user.id,
        status=status,
        payment_method=PaymentMethod.COD,
        payment_status=PaymentStatus.NOT_REQUIRED,
        customer_name="Inventory Buyer",
        customer_email="inventory@example.com",
        customer_phone="9876543210",
        address_line1="12 MG Road",
        address_line2=None,
        city="Pune",
        state="Maharashtra",
        pincode="411001",
        country="IN",
        subtotal=line_total,
        delivery_charge=Decimal("0.00"),
        discount=Decimal("0.00"),
        total=line_total,
    )
    order.items.append(
        OrderItem(
            product_id=product.id,
            product_name=product.name,
            unit_price=unit_price,
            quantity=quantity,
            line_total=line_total,
        )
    )
    session.add(order)
    await session.flush()
    await session.commit()
    return order


async def movement_rows(session: AsyncSession) -> list[InventoryMovement]:
    result = await session.execute(
        select(InventoryMovement).order_by(
            InventoryMovement.created_at.asc(), InventoryMovement.id.asc()
        )
    )
    return list(result.scalars().all())


async def adjust(client: AsyncClient, headers, reference: str, body: dict):
    return await client.post(
        f"{INVENTORY}/{reference}/adjust", json=body, headers=headers
    )


class TestAuth:
    async def test_inventory_requires_login(self, client: AsyncClient):
        response = await client.get(INVENTORY)
        assert response.status_code == 401

    async def test_customers_cannot_read_inventory(
        self, client: AsyncClient, customer_headers
    ):
        response = await client.get(INVENTORY, headers=customer_headers)
        assert response.status_code == 403

    async def test_customers_cannot_adjust_stock(
        self, client: AsyncClient, session: AsyncSession, customer_headers
    ):
        product = await make_product(session, stock_quantity=10)
        response = await adjust(
            client,
            customer_headers,
            product.slug,
            {"mode": "add", "quantity": 1, "reason": "restock"},
        )
        assert response.status_code == 403


class TestReport:
    async def test_default_report_is_active_and_scarcest_first(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        body = data(await client.get(INVENTORY, headers=admin_headers))
        assert [row["name"] for row in body["products"]] == [
            "Gone",
            "Scarce",
            "Plenty",
        ]
        assert body["total"] == 3
        assert body["filters"] == {}

    async def test_rows_carry_stock_bands_and_identity(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        body = data(await client.get(INVENTORY, headers=admin_headers))
        rows = {row["name"]: row for row in body["products"]}
        assert rows["Gone"]["in_stock"] is False
        assert rows["Gone"]["is_low_stock"] is False
        assert rows["Scarce"]["in_stock"] is True
        assert rows["Scarce"]["is_low_stock"] is True
        assert rows["Plenty"]["is_low_stock"] is False
        assert rows["Scarce"]["category"] == "inventory-cakes"
        assert rows["Scarce"]["category_name"] == "Inventory Cakes"
        assert rows["Scarce"]["sku"] == "SCARCE-1"

    async def test_status_filters_are_mutually_exclusive(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        out = data(
            await client.get(INVENTORY, params={"status": "out"}, headers=admin_headers)
        )
        low = data(
            await client.get(INVENTORY, params={"status": "low"}, headers=admin_headers)
        )
        in_stock = data(
            await client.get(INVENTORY, params={"status": "in"}, headers=admin_headers)
        )
        assert [row["name"] for row in out["products"]] == ["Gone"]
        assert [row["name"] for row in low["products"]] == ["Scarce"]
        assert [row["name"] for row in in_stock["products"]] == ["Scarce", "Plenty"]

    async def test_search_matches_name_sku_and_slug(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        for query in ("scarce", "SCARCE-1", "scarc"):
            body = data(
                await client.get(INVENTORY, params={"q": query}, headers=admin_headers)
            )
            assert [row["name"] for row in body["products"]] == ["Scarce"]

    async def test_category_filter_uses_the_category_slug(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        body = data(
            await client.get(
                INVENTORY,
                params={"category": "inventory-cakes"},
                headers=admin_headers,
            )
        )
        assert body["total"] == 3
        empty = data(
            await client.get(
                INVENTORY, params={"category": "missing"}, headers=admin_headers
            )
        )
        assert empty["total"] == 0

    async def test_inactive_products_are_opt_in(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        excluded = data(await client.get(INVENTORY, headers=admin_headers))
        included = data(
            await client.get(
                INVENTORY,
                params={"include_inactive": True},
                headers=admin_headers,
            )
        )
        assert excluded["total"] == 3
        assert included["total"] == 4
        assert "Retired" in [row["name"] for row in included["products"]]

    async def test_low_stock_threshold_changes_the_low_band(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        low = data(
            await client.get(
                INVENTORY,
                params={"low_stock_threshold": 19},
                headers=admin_headers,
            )
        )
        assert [row["name"] for row in low["products"] if row["is_low_stock"]] == [
            "Scarce"
        ]
        wider = data(
            await client.get(
                INVENTORY,
                params={"low_stock_threshold": 20},
                headers=admin_headers,
            )
        )
        assert wider["low_stock_threshold"] == 20
        assert [row["name"] for row in wider["products"] if row["is_low_stock"]] == [
            "Scarce",
            "Plenty",
        ]

    async def test_pagination_and_sort_are_deterministic(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        await report_catalogue(session)
        first = data(
            await client.get(
                INVENTORY,
                params={"page": 1, "limit": 2, "sort": "name"},
                headers=admin_headers,
            )
        )
        second = data(
            await client.get(
                INVENTORY,
                params={"page": 2, "limit": 2, "sort": "name"},
                headers=admin_headers,
            )
        )
        assert [row["name"] for row in first["products"]] == ["Gone", "Plenty"]
        assert [row["name"] for row in second["products"]] == ["Scarce"]
        assert first["pages"] == 2

    async def test_reserved_and_sold_come_from_order_history(
        self,
        client: AsyncClient,
        session: AsyncSession,
        admin_headers,
        customer,
    ):
        catalogue = await report_catalogue(session)
        product = catalogue["scarce"]
        await make_order(
            session, customer, product, status=OrderStatus.PENDING, quantity=2
        )
        await make_order(
            session, customer, product, status=OrderStatus.SHIPPED, quantity=1
        )
        await make_order(
            session, customer, product, status=OrderStatus.DELIVERED, quantity=4
        )
        await make_order(
            session, customer, product, status=OrderStatus.CANCELLED, quantity=9
        )

        body = data(
            await client.get(
                INVENTORY, params={"q": "Scarce"}, headers=admin_headers
            )
        )
        row = body["products"][0]
        assert row["reserved_quantity"] == 3
        assert row["sold_quantity"] == 4

    async def test_summary_reports_catalogue_totals(
        self,
        client: AsyncClient,
        session: AsyncSession,
        admin_headers,
        customer,
    ):
        catalogue = await report_catalogue(session)
        product = catalogue["scarce"]
        await make_order(
            session, customer, product, status=OrderStatus.CONFIRMED, quantity=2
        )
        await make_order(
            session, customer, product, status=OrderStatus.DELIVERED, quantity=4
        )

        body = data(
            await client.get(
                f"{INVENTORY}/summary", headers=admin_headers
            )
        )
        assert body["total_products"] == 4
        assert body["active_products"] == 3
        assert body["available_units"] == 23
        assert body["reserved_units"] == 2
        assert body["sold_units"] == 4
        assert Decimal(body["inventory_value"]) == Decimal("1597.00")
        assert body["low_stock"] == 1
        assert body["out_of_stock"] == 1
        assert body["in_stock"] == 2


class TestAdjust:
    async def test_add_records_a_restock_for_the_admin(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        response = await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock", "note": "Evening delivery"},
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["previous_quantity"] == 10
        assert body["new_quantity"] == 15
        assert body["delta"] == 5
        assert body["product"]["stock_quantity"] == 15
        assert body["movement"]["movement_type"] == "restock"
        assert body["movement"]["reason"] == "restock"
        assert body["movement"]["performed_by_name"] == "Catalogue Admin"
        assert body["movement"]["performed_by_email"]
        assert body["movement"]["reference_type"] == "product"
        assert body["movement"]["reference_id"] == str(product.id)

    async def test_reduce_records_a_reduction(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        body = data(
            await adjust(
                client,
                admin_headers,
                str(product.id),
                {"mode": "reduce", "quantity": 3, "reason": "damaged"},
            )
        )
        assert body["new_quantity"] == 7
        assert body["movement"]["movement_type"] == "reduction"
        assert body["movement"]["quantity_change"] == -3

    async def test_set_is_an_absolute_physical_count(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        body = data(
            await adjust(
                client,
                admin_headers,
                product.slug,
                {"mode": "set", "quantity": 4, "reason": "correction"},
            )
        )
        assert body["previous_quantity"] == 10
        assert body["new_quantity"] == 4
        assert body["movement"]["movement_type"] == "adjustment"
        assert body["movement"]["quantity_change"] == -6

    async def test_set_to_the_same_quantity_is_a_conflict(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        response = await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "set", "quantity": 10, "reason": "correction"},
        )
        assert response.status_code == 409
        assert response.json()["error_code"] == "no_stock_change"
        assert await session.scalar(select(func.count()).select_from(InventoryMovement)) == 0

    async def test_reducing_below_zero_is_refused(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        response = await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "reduce", "quantity": 11, "reason": "lost"},
        )
        assert response.status_code == 409
        assert response.json()["error_code"] == "insufficient_stock"
        await session.refresh(product)
        assert product.stock_quantity == 10
        assert await session.scalar(select(func.count()).select_from(InventoryMovement)) == 0

    async def test_zero_add_or_reduce_is_invalid(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        reference = product.slug
        for mode in ("add", "reduce"):
            response = await adjust(
                client,
                admin_headers,
                reference,
                {"mode": mode, "quantity": 0, "reason": "other"},
            )
            assert response.status_code == 422

    async def test_unknown_product_is_a_404(self, client: AsyncClient, admin_headers):
        response = await adjust(
            client,
            admin_headers,
            "missing-product",
            {"mode": "add", "quantity": 1, "reason": "restock"},
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "product_not_found"

    async def test_inactive_products_can_still_be_adjusted(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(
            session, stock_quantity=2, is_active=False
        )
        body = data(
            await adjust(
                client,
                admin_headers,
                product.slug,
                {"mode": "add", "quantity": 3, "reason": "returned"},
            )
        )
        assert body["new_quantity"] == 5

    async def test_editing_stock_through_the_product_form_writes_correction(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        response = await client.patch(
            f"/api/v1/products/{product.slug}",
            json={"stock_quantity": 12},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        movement = (await movement_rows(session))[0]
        assert movement.movement_type is InventoryMovementType.ADJUSTMENT
        assert movement.reason == InventoryReason.CORRECTION.value
        assert movement.quantity_change == 2
        assert movement.note == "Changed through the product form"

    async def test_creating_a_product_with_stock_writes_initial(
        self, client: AsyncClient, session: AsyncSession, admin_headers, category
    ):
        response = await client.post(
            "/api/v1/products",
            json=product_payload(category.slug, stock_quantity=25),
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        movement = (await movement_rows(session))[0]
        assert movement.movement_type is InventoryMovementType.INITIAL
        assert movement.reason == InventoryReason.INITIAL.value
        assert movement.previous_quantity == 0
        assert movement.new_quantity == 25


class TestMovements:
    async def test_movements_are_listed_newest_first(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock"},
        )
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "reduce", "quantity": 2, "reason": "damaged"},
        )
        body = data(
            await client.get(
                f"{INVENTORY}/movements",
                params={"product": product.slug},
                headers=admin_headers,
            )
        )
        assert body["total"] == 2
        assert [row["movement_type"] for row in body["movements"]] == [
            "reduction",
            "restock",
        ]
        assert body["movements"][0]["product_name"] == product.name
        assert body["movements"][0]["product_slug"] == product.slug

    async def test_movements_can_be_filtered_by_type_and_reason(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock"},
        )
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "reduce", "quantity": 2, "reason": "damaged"},
        )
        by_type = data(
            await client.get(
                f"{INVENTORY}/movements",
                params={"movement_type": "reduction"},
                headers=admin_headers,
            )
        )
        by_reason = data(
            await client.get(
                f"{INVENTORY}/movements",
                params={"reason": "restock"},
                headers=admin_headers,
            )
        )
        assert [row["movement_type"] for row in by_type["movements"]] == ["reduction"]
        assert [row["reason"] for row in by_reason["movements"]] == ["restock"]

    async def test_product_history_is_available_by_slug_and_uuid(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock"},
        )
        for reference in (product.slug, str(product.id)):
            body = data(
                await client.get(
                    f"{INVENTORY}/{reference}/movements", headers=admin_headers
                )
            )
            assert body["total"] == 1
            assert body["filters"]["product"] == product.slug

    async def test_missing_product_history_is_a_404(
        self, client: AsyncClient, admin_headers
    ):
        response = await client.get(
            f"{INVENTORY}/missing/movements", headers=admin_headers
        )
        assert response.status_code == 404

    async def test_summary_tallies_in_out_and_groups(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock"},
        )
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "reduce", "quantity": 2, "reason": "damaged"},
        )
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "set", "quantity": 10, "reason": "correction"},
        )
        body = data(
            await client.get(
                f"{INVENTORY}/movements/summary",
                params={"product": product.slug},
                headers=admin_headers,
            )
        )
        assert body["total_movements"] == 3
        assert body["total_in"] == 5
        assert body["total_out"] == 5
        assert body["net_change"] == 0
        assert body["by_type"] == {
            "restock": 5,
            "reduction": -2,
            "adjustment": -3,
        }
        assert body["by_reason"] == {
            "restock": 5,
            "damaged": -2,
            "correction": -3,
        }

    async def test_export_is_csv_with_a_bom(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await make_product(session, stock_quantity=10)
        await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 5, "reason": "restock", "note": "line one"},
        )
        response = await client.get(
            f"{INVENTORY}/movements/export",
            params={"product": product.slug},
            headers=admin_headers,
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]
        text = response.text
        assert text.startswith("\ufeff")
        assert "movement_id,created_at,product_id,product_name" in text
        assert product.name in text
        assert "restock" in text
        assert "line one" in text

    async def test_export_requires_admin_permissions(
        self, client: AsyncClient, customer_headers
    ):
        response = await client.get(
            f"{INVENTORY}/movements/export", headers=customer_headers
        )
        assert response.status_code == 403


class TestOrderLedger:
    async def test_placing_and_cancelling_an_order_writes_both_movements(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers,
        admin_headers,
    ):
        product = await make_product(session, stock_quantity=10)
        placed = await client.post(
            ORDERS,
            json={
                "name": "Asha Menon",
                "email": "asha@example.com",
                "phone": "9876543210",
                "address": {
                    "line1": "12 MG Road",
                    "line2": None,
                    "city": "Pune",
                    "state": "Maharashtra",
                    "pincode": "411001",
                },
                "payment_method": "cod",
                "items": [{"product_id": str(product.id), "quantity": 3}],
            },
            headers=customer_headers,
        )
        assert placed.status_code == 201, placed.text
        order_id = data(placed)["id"]

        sale = data(
            await client.get(
                f"{INVENTORY}/{product.slug}/movements", headers=admin_headers
            )
        )
        assert sale["total"] == 1
        assert sale["movements"][0]["movement_type"] == "sale"
        assert sale["movements"][0]["quantity_change"] == -3
        assert sale["movements"][0]["reference_type"] == "order"
        assert sale["movements"][0]["reference_id"] == order_id

        cancelled = await client.post(
            f"{ORDERS}/{order_id}/cancel", headers=customer_headers
        )
        assert cancelled.status_code == 200, cancelled.text

        history = data(
            await client.get(
                f"{INVENTORY}/{product.slug}/movements", headers=admin_headers
            )
        )
        assert history["total"] == 2
        assert history["movements"][0]["movement_type"] == "cancellation"
        assert history["movements"][0]["quantity_change"] == 3
        assert history["movements"][0]["reference_id"] == order_id

    async def test_cancelled_order_returns_its_units_to_available_stock(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer_headers,
        admin_headers,
    ):
        product = await make_product(session, stock_quantity=10)
        placed = await client.post(
            ORDERS,
            json={
                "name": "Asha Menon",
                "email": "asha@example.com",
                "phone": "9876543210",
                "address": {
                    "line1": "12 MG Road",
                    "line2": None,
                    "city": "Pune",
                    "state": "Maharashtra",
                    "pincode": "411001",
                },
                "payment_method": "cod",
                "items": [{"product_id": str(product.id), "quantity": 3}],
            },
            headers=customer_headers,
        )
        order_id = data(placed)["id"]
        await client.post(f"{ORDERS}/{order_id}/cancel", headers=customer_headers)
        report = data(
            await client.get(
                INVENTORY, params={"q": product.name}, headers=admin_headers
            )
        )
        assert report["products"][0]["stock_quantity"] == 10


class TestDatabaseLedger:
    async def test_rows_cannot_be_inconsistent(
        self, session: AsyncSession
    ):
        product = await make_product(session)
        movement = InventoryMovement(
            product_id=product.id,
            movement_type=InventoryMovementType.ADJUSTMENT,
            reason="other",
            quantity_change=2,
            previous_quantity=5,
            new_quantity=8,
        )
        session.add(movement)
        with pytest.raises(Exception):
            await session.flush()

    async def test_zero_quantity_movement_is_rejected(
        self, session: AsyncSession
    ):
        product = await make_product(session)
        movement = InventoryMovement(
            product_id=product.id,
            movement_type=InventoryMovementType.ADJUSTMENT,
            reason="other",
            quantity_change=0,
            previous_quantity=5,
            new_quantity=5,
        )
        session.add(movement)
        with pytest.raises(Exception):
            await session.flush()

    async def test_unknown_reason_is_still_valid_text_but_api_validates_it(
        self,
        client: AsyncClient,
        session: AsyncSession,
        admin_headers,
    ):
        product = await make_product(session)
        response = await adjust(
            client,
            admin_headers,
            product.slug,
            {"mode": "add", "quantity": 1, "reason": "not-a-real-reason"},
        )
        assert response.status_code == 422
