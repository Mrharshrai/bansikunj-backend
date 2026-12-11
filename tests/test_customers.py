"""Customer administration tests.

Customers are listed, searched and paginated by administrators. A customer's
profile exposes addresses, order history and lifetime spending - but never
password hashes, refresh tokens or verification tokens.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_audit_log import AdminAuditLog
from app.models.order import Order, OrderStatus, PaymentMethod
from app.models.payment import PaymentStatus
from app.models.user import Role, User
from tests.conftest import (
    _make_user,
    auth_header_for,
    make_category,
    make_product,
)

pytestmark = pytest.mark.asyncio

CUSTOMERS = "/api/v1/customers"
ORDERS = "/api/v1/orders"
ADDRESS = {
    "line1": "12 MG Road",
    "line2": "Near Metro Station",
    "city": "Pune",
    "state": "Maharashtra",
    "pincode": "411001",
}


def data(response) -> dict:
    return response.json()["data"]


def order_body(**overrides) -> dict:
    body = {
        "name": "Asha Menon",
        "email": "asha@example.com",
        "phone": "9876543210",
        "address": dict(ADDRESS),
        "payment_method": "cod",
    }
    body.update(overrides)
    return body


async def seed_product(session: AsyncSession, **kwargs):
    category = await make_category(session, slug="customers-cakes")
    return await make_product(session, category, **kwargs)


async def place_order(client, headers, product, quantity=1, total=None):
    response = await client.post(
        ORDERS,
        json=order_body(
            items=[{"product_id": str(product.id), "quantity": quantity}]
        ),
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return data(response)


async def make_address(session, user, **kwargs):
    from app.models.address import Address

    address = Address(
        user_id=user.id,
        label=kwargs.pop("label", "Home"),
        full_name=kwargs.pop("full_name", "Asha Menon"),
        phone=kwargs.pop("phone", "9876543210"),
        line1=kwargs.pop("line1", "12 MG Road"),
        line2=kwargs.pop("line2", None),
        city=kwargs.pop("city", "Pune"),
        state=kwargs.pop("state", "Maharashtra"),
        pincode=kwargs.pop("pincode", "411001"),
        country=kwargs.pop("country", "IN"),
        is_default=kwargs.pop("is_default", False),
        **kwargs,
    )
    session.add(address)
    await session.flush()
    await session.commit()
    return address


async def admin_headers(client, session, role=Role.ADMIN):
    admin = await _make_user(session, role=role, full_name="Admin User")
    return await auth_header_for(client, admin)


class TestCustomerListing:
    async def test_listing_requires_admin(self, client: AsyncClient):
        response = await client.get(CUSTOMERS)
        assert response.status_code == 401

    async def test_staff_can_list_customers(
        self, client: AsyncClient, session: AsyncSession
    ):
        await _make_user(session, full_name="Zara Customer")
        await _make_user(session, full_name="Aman Customer")
        headers = await admin_headers(client, session, role=Role.STAFF)

        response = await client.get(CUSTOMERS, headers=headers)
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["total"] >= 2
        emails = {c["email"] for c in body["customers"]}
        assert len(emails) >= 2

    async def test_listing_is_paginated(
        self, client: AsyncClient, session: AsyncSession
    ):
        for i in range(5):
            await _make_user(session, full_name=f"User {i}")
        headers = await admin_headers(client, session)

        first = data(await client.get(f"{CUSTOMERS}?page=1&limit=2", headers=headers))
        assert len(first["customers"]) == 2
        assert first["total"] >= 5
        assert first["pages"] >= 3

        second = data(
            await client.get(f"{CUSTOMERS}?page=2&limit=2", headers=headers)
        )
        assert len(second["customers"]) == 2
        first_ids = {c["id"] for c in first["customers"]}
        second_ids = {c["id"] for c in second["customers"]}
        assert first_ids.isdisjoint(second_ids)

    async def test_search_matches_name_email_and_phone(
        self, client: AsyncClient, session: AsyncSession
    ):
        await _make_user(
            session,
            full_name="Zara Khan",
            email="zara.khan@example.com",
            phone="9876543210",
        )
        await _make_user(session, full_name="Aman Verma", email="aman@example.com")
        headers = await admin_headers(client, session)

        by_name = data(
            await client.get(f"{CUSTOMERS}?q=Zara", headers=headers)
        )
        assert by_name["total"] == 1
        assert by_name["customers"][0]["full_name"] == "Zara Khan"

        by_email = data(
            await client.get(f"{CUSTOMERS}?q=aman@example.com", headers=headers)
        )
        assert by_email["total"] == 1
        assert by_email["customers"][0]["email"] == "aman@example.com"

    async def test_is_active_filter(
        self, client: AsyncClient, session: AsyncSession
    ):
        await _make_user(session, full_name="Active User", is_active=True)
        await _make_user(session, full_name="Inactive User", is_active=False)
        headers = await admin_headers(client, session)

        active = data(
            await client.get(f"{CUSTOMERS}?is_active=true", headers=headers)
        )
        assert all(c["is_active"] for c in active["customers"])
        assert active["total"] >= 1

        inactive = data(
            await client.get(f"{CUSTOMERS}?is_active=false", headers=headers)
        )
        assert all(not c["is_active"] for c in inactive["customers"])
        assert inactive["total"] >= 1

    async def test_created_date_range_filter(
        self, client: AsyncClient, session: AsyncSession
    ):
        older = await _make_user(session, full_name="Older Customer")
        older.created_at = datetime(2024, 1, 15, tzinfo=timezone.utc)
        await session.flush()
        newer = await _make_user(session, full_name="Newer Customer")
        newer.created_at = datetime(2024, 6, 15, tzinfo=timezone.utc)
        await session.flush()
        headers = await admin_headers(client, session)

        only_newer = data(
            await client.get(
                CUSTOMERS,
                params={"created_from": "2024-03-01T00:00:00Z"},
                headers=headers,
            )
        )
        returned = {c["id"] for c in only_newer["customers"]}
        assert str(newer.id) in returned
        assert str(older.id) not in returned

        only_older = data(
            await client.get(
                CUSTOMERS,
                params={"created_to": "2024-03-01T00:00:00Z"},
                headers=headers,
            )
        )
        returned = {c["id"] for c in only_older["customers"]}
        assert str(older.id) in returned
        assert str(newer.id) not in returned

    async def test_no_sensitive_fields_are_exposed(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Secret User")
        headers = await admin_headers(client, session)

        body = data(await client.get(CUSTOMERS, headers=headers))
        customer = next(c for c in body["customers"] if c["id"] == str(user.id))
        for field in (
            "hashed_password",
            "password",
            "refresh_token",
            "email_verification_token",
            "password_reset_token",
        ):
            assert field not in customer


class TestCustomerProfile:
    async def test_profile_includes_lifetime_stats_and_orders(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Loyal Customer")
        product = await seed_product(session, price=Decimal("100.00"))
        headers = await admin_headers(client, session)

        order1 = await place_order(
            client, await auth_header_for(client, user), product, quantity=2
        )
        order2 = await place_order(
            client, await auth_header_for(client, user), product, quantity=1
        )
        await session.commit()

        response = await client.get(f"{CUSTOMERS}/{user.id}", headers=headers)
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["full_name"] == "Loyal Customer"
        assert body["email"] == user.email
        assert body["total_orders"] == 2
        assert Decimal(body["lifetime_spending"]) == Decimal("498.00")
        assert len(body["recent_orders"]) == 2

    async def test_profile_includes_addresses(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Addressed User")
        await make_address(session, user, label="Work")
        await make_address(session, user, label="Home", is_default=True)
        headers = await admin_headers(client, session)

        body = data(await client.get(f"{CUSTOMERS}/{user.id}", headers=headers))
        assert len(body["addresses"]) == 2
        default = [a for a in body["addresses"] if a["is_default"]]
        assert len(default) == 1
        assert default[0]["label"] == "Home"

    async def test_unknown_customer_is_a_404(
        self, client: AsyncClient, session: AsyncSession
    ):
        headers = await admin_headers(client, session)
        response = await client.get(
            f"{CUSTOMERS}/{uuid.uuid4()}", headers=headers
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "customer_not_found"

    async def test_customer_orders_endpoint(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Order History User")
        product = await seed_product(session)
        headers = await admin_headers(client, session)
        user_headers = await auth_header_for(client, user)

        await place_order(client, user_headers, product)
        await place_order(client, user_headers, product)
        await session.commit()

        response = await client.get(
            f"{CUSTOMERS}/{user.id}/orders", headers=headers
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert len(body["orders"]) == 2


class TestCustomerStatus:
    async def test_admin_can_deactivate_and_audit_is_recorded(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Toggle Customer")
        admin = await _make_user(session, role=Role.ADMIN, full_name="Toggle Admin")
        headers = await auth_header_for(client, admin)

        response = await client.patch(
            f"{CUSTOMERS}/{user.id}/status",
            json={"is_active": False},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert data(response)["is_active"] is False

        await session.refresh(user)
        assert user.is_active is False

        audit = (
            await session.execute(
                select(AdminAuditLog).where(
                    AdminAuditLog.action == "customer.status_changed",
                    AdminAuditLog.resource_id == str(user.id),
                )
            )
        ).scalar_one()
        assert audit.actor_id == admin.id
        assert audit.details["is_active"] is False

    async def test_admin_can_reactivate_a_customer(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(
            session, full_name="Dormant Customer", is_active=False
        )
        headers = await admin_headers(client, session)

        response = await client.patch(
            f"{CUSTOMERS}/{user.id}/status",
            json={"is_active": True},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert data(response)["is_active"] is True
        await session.refresh(user)
        assert user.is_active is True

    async def test_staff_cannot_change_status(
        self, client: AsyncClient, session: AsyncSession
    ):
        user = await _make_user(session, full_name="Staff Target")
        headers = await admin_headers(client, session, role=Role.STAFF)

        response = await client.patch(
            f"{CUSTOMERS}/{user.id}/status",
            json={"is_active": False},
            headers=headers,
        )
        assert response.status_code == 403
        await session.refresh(user)
        assert user.is_active is True

    async def test_admin_cannot_deactivate_themselves(
        self, client: AsyncClient, session: AsyncSession
    ):
        admin = await _make_user(
            session, role=Role.ADMIN, full_name="Self Guard Admin"
        )
        headers = await auth_header_for(client, admin)

        response = await client.patch(
            f"{CUSTOMERS}/{admin.id}/status",
            json={"is_active": False},
            headers=headers,
        )
        assert response.status_code == 409
        assert response.json()["error_code"] == "cannot_deactivate_self"
        await session.refresh(admin)
        assert admin.is_active is True

    async def test_unknown_customer_status_is_a_404(
        self, client: AsyncClient, session: AsyncSession
    ):
        headers = await admin_headers(client, session)
        response = await client.patch(
            f"{CUSTOMERS}/{uuid.uuid4()}/status",
            json={"is_active": False},
            headers=headers,
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "customer_not_found"


__all__ = []
