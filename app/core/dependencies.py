"""Reusable FastAPI dependencies.

Auth dependencies resolve the caller once per request and expose them as
``CurrentUser``. Route handlers never inspect roles themselves; they declare
``Depends(require_role(Role.ADMIN))`` instead, so authorisation lives in one
place and cannot be forgotten inconsistently.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.user import Role, User
from ..services.audit_service import AuditService
from ..services.auth_service import AuthService
from ..services.email_service import EmailService, get_email_service
from ..services.image_storage import ImageStorage, get_image_storage
from .config import Settings, get_settings
from .database import get_db
from .exceptions import ForbiddenError, UnauthorizedError
from .permissions import ALL_PERMISSIONS, Permission, effective_permissions
from .security import TokenError, TokenType, decode_token

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Paste the access token returned by /auth/login.",
)

SettingsDep = Annotated[Settings, Depends(get_settings)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db)]


EmailServiceDep = Annotated[EmailService, Depends(get_email_service)]


def get_image_storage_dependency(settings: SettingsDep) -> ImageStorage:
    """Provide object storage, chosen by configuration.

    Exposed as its own dependency so tests can override it with a fake and never
    touch the filesystem or Cloudinary.
    """
    return get_image_storage(settings)


ImageStorageDep = Annotated[ImageStorage, Depends(get_image_storage_dependency)]


def get_audit_service(session: DbSessionDep) -> AuditService:
    """Build the audit service for the request's session."""
    return AuditService(session)


AuditServiceDep = Annotated[AuditService, Depends(get_audit_service)]


def get_auth_service(
    session: DbSessionDep, email_service: EmailServiceDep
) -> AuthService:
    """Build the auth service for the request's session and mail transport."""
    return AuthService(session, email_service=email_service)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def _extract_bearer_token(
    credentials: HTTPAuthorizationCredentials | None,
) -> str:
    if credentials is None or not credentials.credentials:
        raise UnauthorizedError(
            "Not authenticated", error_code="missing_credentials"
        )
    return credentials.credentials


async def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
    auth: AuthServiceDep,
) -> User:
    """Resolve the authenticated, active user or raise 401/403."""
    token = _extract_bearer_token(credentials)
    try:
        payload = decode_token(token, expected_type=TokenType.ACCESS)
    except TokenError as exc:
        raise UnauthorizedError(str(exc), error_code="invalid_token") from exc

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise UnauthorizedError("Token is invalid", error_code="invalid_token") from exc

    user = await auth.users.get_by_id(user_id)
    if user is None:
        raise UnauthorizedError("Account no longer exists", error_code="unknown_user")
    if not user.is_active:
        raise ForbiddenError(
            "This account has been deactivated", error_code="account_inactive"
        )
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_optional_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
    auth: AuthServiceDep,
) -> User | None:
    """Like :func:`get_current_user` but returns ``None`` for anonymous callers."""
    if credentials is None or not credentials.credentials:
        return None
    try:
        payload = decode_token(credentials.credentials, expected_type=TokenType.ACCESS)
        user_id = uuid.UUID(str(payload["sub"]))
    except (TokenError, KeyError, ValueError):
        return None
    user = await auth.users.get_by_id(user_id)
    return user if user is not None and user.is_active else None


OptionalUser = Annotated[User | None, Depends(get_optional_user)]


def require_role(
    *allowed: Role,
) -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency factory enforcing that the caller holds one of ``allowed``.

    Usage::

        @router.delete("/{product_id}", dependencies=[Depends(require_role(Role.ADMIN))])

        # or, when the handler needs the user object:
        @router.get("/reports")
        async def reports(user: Annotated[User, Depends(require_role(Role.ADMIN, Role.STAFF))]):
            ...

    Raises:
        ForbiddenError: 403 when the caller's role is not permitted.
    """
    permitted = frozenset(allowed)
    if not permitted:
        raise ValueError("require_role() needs at least one role")

    async def _dependency(user: CurrentUser) -> User:
        if user.role not in permitted:
            raise ForbiddenError(
                "You do not have permission to perform this action",
                error_code="insufficient_role",
                details={"required_roles": sorted(role.value for role in permitted)},
            )
        return user

    role_names = ", ".join(sorted(role.value for role in permitted))
    _dependency.__name__ = f"require_role_{'_'.join(sorted(r.value for r in permitted))}"
    _dependency.__doc__ = f"Require one of these roles: {role_names}."
    return _dependency


def require_permission(
    *required: Permission, require_all: bool = False
) -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency factory enforcing fine-grained administrative permissions.

    ``*:manage`` implies the matching ``*:view`` permission. Role assignments
    are read from the database on every request, so a role change takes effect
    without waiting for the access token to expire.
    """

    permitted = frozenset(required)
    if not permitted:
        raise ValueError("require_permission() needs at least one permission")

    async def _dependency(user: CurrentUser) -> User:
        granted = effective_permissions(user.role)
        allowed = all(permission in granted for permission in permitted) if require_all else any(
            permission in granted for permission in permitted
        )
        if not allowed:
            raise ForbiddenError(
                "You do not have permission to perform this action",
                error_code="insufficient_role",
                details={
                    "required_permissions": sorted(
                        permission.value for permission in permitted
                    ),
                    "mode": "all" if require_all else "any",
                },
            )
        return user

    mode = "all" if require_all else "any"
    _dependency.__name__ = f"require_permission_{mode}_" + "_".join(
        sorted(permission.value.replace(":", "_") for permission in permitted)
    )
    _dependency.__doc__ = f"Require {mode} of these permissions: {', '.join(sorted(p.value for p in permitted))}."
    return _dependency


@dataclass(frozen=True)
class AdminContext:
    """Authenticated admin actor plus the tools needed to audit their actions."""

    user: User
    audit: AuditService
    request: Request

    async def record(
        self,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        await self.audit.record(
            actor=self.user,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details,
            request=self.request,
        )


def admin_context(
    *required: Permission, require_all: bool = False
) -> Callable[..., Coroutine[Any, Any, AdminContext]]:
    """Combine permission enforcement with an audit-ready admin actor."""

    permission_dependency = require_permission(*required, require_all=require_all)

    async def _dependency(
        user: Annotated[User, Depends(permission_dependency)],
        audit: AuditServiceDep,
        request: Request,
    ) -> AdminContext:
        return AdminContext(user=user, audit=audit, request=request)

    # Deferred annotations cannot resolve ``permission_dependency`` (a closure
    # local), so FastAPI needs the concrete Annotated alias on the function.
    _dependency.__annotations__["user"] = Annotated[User, Depends(permission_dependency)]
    _dependency.__name__ = permission_dependency.__name__.replace(
        "require_permission_", "admin_context_"
    )
    return _dependency


require_admin = require_role(Role.ADMIN, Role.SUPER_ADMIN)
require_staff = require_role(Role.ADMIN, Role.SUPER_ADMIN, Role.STAFF)
require_any_admin_permission = require_permission(*ALL_PERMISSIONS)

__all__ = [
    "SettingsDep",
    "DbSessionDep",
    "AuthServiceDep",
    "EmailServiceDep",
    "AuditServiceDep",
    "ImageStorageDep",
    "get_image_storage_dependency",
    "CurrentUser",
    "OptionalUser",
    "bearer_scheme",
    "AdminContext",
    "get_settings",
    "get_db",
    "get_auth_service",
    "get_audit_service",
    "get_current_user",
    "get_optional_user",
    "require_role",
    "require_permission",
    "require_admin",
    "require_staff",
    "require_any_admin_permission",
    "admin_context",
]
