"""Fine-grained admin permissions and the administrative audit trail."""
from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import (
    Permission,
    effective_permissions,
    permissions_for_role,
)
from app.models.admin_audit_log import AdminAuditLog
from app.models.user import Role, User
from tests.conftest import _make_user, auth_header_for, make_product, product_payload

MANAGE_VIEW_PAIRS = (
    (Permission.ORDERS_MANAGE, Permission.ORDERS_VIEW),
    (Permission.PRODUCTS_MANAGE, Permission.PRODUCTS_VIEW),
    (Permission.CATEGORIES_MANAGE, Permission.CATEGORIES_VIEW),
    (Permission.INVENTORY_MANAGE, Permission.INVENTORY_VIEW),
    (Permission.OFFERS_MANAGE, Permission.OFFERS_VIEW),
    (Permission.CUSTOMERS_MANAGE, Permission.CUSTOMERS_VIEW),
    (Permission.PAYMENTS_MANAGE, Permission.PAYMENTS_VIEW),
    (Permission.STAFF_MANAGE, Permission.STAFF_VIEW),
    (Permission.SETTINGS_MANAGE, Permission.SETTINGS_VIEW),
)


async def _headers_for_role(
    client: AsyncClient, session: AsyncSession, role: Role
) -> tuple[dict[str, str], User]:
    user = await _make_user(session, role=role, full_name=f"{role.value} actor")
    return await auth_header_for(client, user), user


@pytest.mark.parametrize(("manage", "view"), MANAGE_VIEW_PAIRS)
def test_manage_permissions_imply_the_matching_view(manage: Permission, view: Permission):
    for role in Role:
        granted = effective_permissions(role)
        if manage in granted:
            assert view in granted, f"{role.value} has {manage} but not {view}"


def test_permissions_are_returned_in_a_stable_order():
    permissions = permissions_for_role(Role.CONTENT_MANAGER)
    assert permissions == sorted(permissions, key=lambda permission: permission.value)
    assert Permission.OFFERS_MANAGE in permissions
    assert Permission.PRODUCTS_MANAGE not in permissions


@pytest.mark.asyncio
async def test_staff_can_read_inventory_but_cannot_adjust_stock(
    client: AsyncClient, session: AsyncSession, category
):
    headers, _ = await _headers_for_role(client, session, Role.STAFF)
    product = await make_product(session, category, stock_quantity=10)

    report = await client.get("/api/v1/products/inventory", headers=headers)
    assert report.status_code == 200, report.text

    response = await client.patch(
        f"/api/v1/products/{product.slug}/stock",
        json={"delta": 1},
        headers=headers,
    )
    assert response.status_code == 403
    body = response.json()
    assert body["error_code"] == "insufficient_role"
    assert body["details"]["required_permissions"] == ["inventory:manage"]


@pytest.mark.asyncio
async def test_content_manager_can_manage_banners_but_not_products(
    client: AsyncClient, session: AsyncSession, category
):
    headers, _ = await _headers_for_role(client, session, Role.CONTENT_MANAGER)

    banner = await client.post(
        "/api/v1/banners",
        json={
            "title": "Festive Sale",
            "subtitle": "Up to 40% off",
            "image_url": "/assets/banners/festive.png",
            "link_url": "/products?tag=festive",
        },
        headers=headers,
    )
    assert banner.status_code == 201, banner.text

    product = await client.post(
        "/api/v1/products", json=product_payload(category.slug), headers=headers
    )
    assert product.status_code == 403


@pytest.mark.asyncio
async def test_product_manager_can_create_products_but_not_change_roles(
    client: AsyncClient, session: AsyncSession, category
):
    headers, _ = await _headers_for_role(client, session, Role.PRODUCT_MANAGER)
    target = await _make_user(session)

    created = await client.post(
        "/api/v1/products", json=product_payload(category.slug), headers=headers
    )
    assert created.status_code == 201, created.text

    response = await client.patch(
        f"/api/v1/users/{target.id}/role", json={"role": "manager"}, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["details"]["required_permissions"] == ["staff:manage"]


@pytest.mark.asyncio
async def test_manager_can_read_orders_but_not_change_roles(
    client: AsyncClient, session: AsyncSession
):
    headers, _ = await _headers_for_role(client, session, Role.MANAGER)
    target = await _make_user(session)

    orders = await client.get("/api/v1/orders/admin/all", headers=headers)
    assert orders.status_code == 200, orders.text

    response = await client.patch(
        f"/api/v1/users/{target.id}/role", json={"role": "admin"}, headers=headers
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_customer_cannot_reach_the_admin_order_list(
    client: AsyncClient, session: AsyncSession
):
    headers, _ = await _headers_for_role(client, session, Role.CUSTOMER)
    response = await client.get("/api/v1/orders/admin/all", headers=headers)
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_super_admin_role_change_is_audited(
    client: AsyncClient, session: AsyncSession
):
    headers, actor = await _headers_for_role(client, session, Role.SUPER_ADMIN)
    target = await _make_user(session, role=Role.CUSTOMER)
    response = await client.patch(
        f"/api/v1/users/{target.id}/role",
        json={"role": "inventory_manager"},
        headers={
            **headers,
            "user-agent": "rbac-test/1.0",
            "x-forwarded-for": "203.0.113.9, 10.0.0.1",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["role"] == "inventory_manager"

    entry = (
        await session.scalars(
            select(AdminAuditLog).where(AdminAuditLog.action == "user.role_changed")
        )
    ).one()
    assert entry.actor_id == actor.id
    assert entry.actor_email == actor.email
    assert entry.resource_type == "user"
    assert entry.resource_id == str(target.id)
    assert entry.details == {"role": "inventory_manager", "email": target.email}
    assert entry.ip_address == "203.0.113.9"
    assert entry.user_agent == "rbac-test/1.0"


@pytest.mark.asyncio
async def test_current_user_response_exposes_permissions(
    client: AsyncClient, session: AsyncSession
):
    headers, _ = await _headers_for_role(client, session, Role.ORDER_MANAGER)
    response = await client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    permissions = response.json()["data"]["permissions"]
    assert "orders:manage" in permissions
    assert "products:manage" not in permissions
