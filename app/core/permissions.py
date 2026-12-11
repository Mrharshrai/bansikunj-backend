"""Permission catalog and role-to-permission mapping for the admin dashboard."""
from __future__ import annotations

from enum import StrEnum

from ..models.user import Role


class Permission(StrEnum):
    """Fine-grained administrative capabilities.

    ``*:view`` grants read access; ``*:manage`` grants writes and implies the
    matching view permission. ``reports:view`` is read-only by definition.
    """

    ORDERS_VIEW = "orders:view"
    ORDERS_MANAGE = "orders:manage"
    PRODUCTS_VIEW = "products:view"
    PRODUCTS_MANAGE = "products:manage"
    CATEGORIES_VIEW = "categories:view"
    CATEGORIES_MANAGE = "categories:manage"
    INVENTORY_VIEW = "inventory:view"
    INVENTORY_MANAGE = "inventory:manage"
    OFFERS_VIEW = "offers:view"
    OFFERS_MANAGE = "offers:manage"
    CUSTOMERS_VIEW = "customers:view"
    CUSTOMERS_MANAGE = "customers:manage"
    PAYMENTS_VIEW = "payments:view"
    PAYMENTS_MANAGE = "payments:manage"
    REPORTS_VIEW = "reports:view"
    STAFF_VIEW = "staff:view"
    STAFF_MANAGE = "staff:manage"
    SETTINGS_VIEW = "settings:view"
    SETTINGS_MANAGE = "settings:manage"


ALL_PERMISSIONS: frozenset[Permission] = frozenset(Permission)

_MANAGE_TO_VIEW = {
    Permission.ORDERS_MANAGE: Permission.ORDERS_VIEW,
    Permission.PRODUCTS_MANAGE: Permission.PRODUCTS_VIEW,
    Permission.CATEGORIES_MANAGE: Permission.CATEGORIES_VIEW,
    Permission.INVENTORY_MANAGE: Permission.INVENTORY_VIEW,
    Permission.OFFERS_MANAGE: Permission.OFFERS_VIEW,
    Permission.CUSTOMERS_MANAGE: Permission.CUSTOMERS_VIEW,
    Permission.PAYMENTS_MANAGE: Permission.PAYMENTS_VIEW,
    Permission.STAFF_MANAGE: Permission.STAFF_VIEW,
    Permission.SETTINGS_MANAGE: Permission.SETTINGS_VIEW,
}

_ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SUPER_ADMIN: ALL_PERMISSIONS,
    Role.ADMIN: ALL_PERMISSIONS - {Permission.SETTINGS_MANAGE},
    Role.MANAGER: frozenset(
        {
            Permission.ORDERS_MANAGE,
            Permission.PRODUCTS_MANAGE,
            Permission.CATEGORIES_MANAGE,
            Permission.INVENTORY_MANAGE,
            Permission.OFFERS_VIEW,
            Permission.CUSTOMERS_VIEW,
            Permission.PAYMENTS_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.ORDER_MANAGER: frozenset(
        {
            Permission.ORDERS_MANAGE,
            Permission.CUSTOMERS_VIEW,
            Permission.PAYMENTS_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.INVENTORY_MANAGER: frozenset(
        {
            Permission.INVENTORY_MANAGE,
            Permission.PRODUCTS_VIEW,
            Permission.CATEGORIES_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.PRODUCT_MANAGER: frozenset(
        {
            Permission.PRODUCTS_MANAGE,
            Permission.CATEGORIES_MANAGE,
            Permission.INVENTORY_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.CONTENT_MANAGER: frozenset(
        {
            Permission.OFFERS_MANAGE,
            Permission.PRODUCTS_VIEW,
            Permission.CATEGORIES_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.STAFF: frozenset(
        {
            Permission.ORDERS_VIEW,
            Permission.PRODUCTS_VIEW,
            Permission.CATEGORIES_VIEW,
            Permission.INVENTORY_VIEW,
            Permission.OFFERS_VIEW,
            Permission.CUSTOMERS_VIEW,
            Permission.PAYMENTS_VIEW,
            Permission.REPORTS_VIEW,
        }
    ),
    Role.DELIVERY_AGENT: frozenset({Permission.ORDERS_VIEW}),
    Role.CUSTOMER: frozenset(),
}


def effective_permissions(role: Role) -> frozenset[Permission]:
    """Return granted permissions with view permissions derived from manage."""
    granted = _ROLE_PERMISSIONS.get(role, frozenset())
    derived = {_MANAGE_TO_VIEW[permission] for permission in granted if permission in _MANAGE_TO_VIEW}
    return granted | derived


def permissions_for_role(role: Role) -> list[Permission]:
    """Return a stable, API-friendly list of the permissions a role grants."""
    return sorted(effective_permissions(role), key=lambda permission: permission.value)


def has_permission(subject: Role | object, permission: Permission) -> bool:
    """Check a role, or any object with a ``role`` attribute, for a permission."""
    role = subject if isinstance(subject, Role) else getattr(subject, "role", None)
    if not isinstance(role, Role):
        return False
    return permission in effective_permissions(role)


def has_any_permission(subject: Role | object, permissions: frozenset[Permission]) -> bool:
    """Return true when the subject holds at least one of the permissions."""
    return any(has_permission(subject, permission) for permission in permissions)


__all__ = [
    "Permission",
    "ALL_PERMISSIONS",
    "effective_permissions",
    "permissions_for_role",
    "has_permission",
    "has_any_permission",
]
