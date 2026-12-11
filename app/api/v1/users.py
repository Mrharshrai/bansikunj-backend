"""Current-user profile endpoints. Every route is scoped to the caller."""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from ...core.dependencies import (
    AdminContext,
    AuthServiceDep,
    CurrentUser,
    DbSessionDep,
    admin_context,
)
from ...core.envelope import SuccessEnvelope
from ...core.logging import get_logger
from ...core.permissions import Permission
from ...schemas.auth import MessageResponse
from ...schemas.user import PasswordChangeRequest, UserOut, UserProfileUpdate, UserRoleUpdate
from ...services.user_service import UserService

logger = get_logger(__name__)

router = APIRouter(prefix="/users", tags=["users"])


def get_user_service(session: DbSessionDep) -> UserService:
    """User service bound to the request's session."""
    return UserService(session)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]
StaffWriteDep = Annotated[AdminContext, Depends(admin_context(Permission.STAFF_MANAGE))]


@router.get(
    "/me", response_model=SuccessEnvelope[UserOut], summary="Fetch the current user"
)
async def read_me(user: CurrentUser) -> SuccessEnvelope[UserOut]:
    """Return the authenticated user.

    ``UserOut`` has no ``hashed_password`` field, so the hash is filtered out by
    FastAPI's response validation rather than merely omitted by convention.
    """
    return SuccessEnvelope[UserOut](
        message="Current user", data=UserOut.model_validate(user, from_attributes=True)
    )


@router.put(
    "/me", response_model=SuccessEnvelope[UserOut], summary="Replace editable profile fields"
)
async def replace_me(
    payload: UserProfileUpdate, user: CurrentUser, service: UserServiceDep
) -> SuccessEnvelope[UserOut]:
    updated = await service.update_profile(user, payload)
    logger.info("user.profile_replaced", user_id=str(user.id))
    return SuccessEnvelope[UserOut](
        message="Profile updated successfully",
        data=UserOut.model_validate(updated, from_attributes=True),
    )


@router.patch(
    "/me", response_model=SuccessEnvelope[UserOut], summary="Partially update the profile"
)
async def patch_me(
    payload: UserProfileUpdate, user: CurrentUser, service: UserServiceDep
) -> SuccessEnvelope[UserOut]:
    """Only fields present in the body are changed; the rest are left alone."""
    updated = await service.update_profile(user, payload)
    logger.info("user.profile_patched", user_id=str(user.id))
    return SuccessEnvelope[UserOut](
        message="Profile updated successfully",
        data=UserOut.model_validate(updated, from_attributes=True),
    )


@router.post(
    "/me/change-password",
    response_model=SuccessEnvelope[MessageResponse],
    summary="Change the password",
)
async def change_password(
    payload: PasswordChangeRequest, user: CurrentUser, auth: AuthServiceDep
) -> SuccessEnvelope[MessageResponse]:
    """Change the password and revoke every existing session."""
    await auth.change_password(user, payload.current_password, payload.new_password)
    message = "Password changed successfully"
    return SuccessEnvelope[MessageResponse](
        message=message, data=MessageResponse(message=message)
    )


@router.patch(
    "/{user_id}/role",
    response_model=SuccessEnvelope[UserOut],
    summary="Change a user's role",
)
async def change_user_role(
    user_id: uuid.UUID,
    payload: UserRoleUpdate,
    actor: StaffWriteDep,
    service: UserServiceDep,
) -> SuccessEnvelope[UserOut]:
    """Administrator-only role assignment, recorded in the audit trail."""
    target = await service.get_user(user_id)
    updated = await service.change_role(target, payload.role)
    await actor.record(
        "user.role_changed",
        "user",
        str(user_id),
        {"role": payload.role.value, "email": updated.email},
    )
    return SuccessEnvelope[UserOut](
        message="User role updated successfully",
        data=UserOut.model_validate(updated, from_attributes=True),
    )
