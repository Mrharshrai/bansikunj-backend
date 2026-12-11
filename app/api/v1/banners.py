"""Banner endpoints.

Reading is public and only ever returns active banners, so the carousel on the
homepage needs no token. Writing requires the ``offers:manage`` permission,
applied by a reusable dependency rather than by inspecting the user inside the
handler.
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Path, Query, UploadFile, status
from pydantic import BaseModel

from ...core.dependencies import (
    AdminContext,
    DbSessionDep,
    ImageStorageDep,
    OptionalUser,
    SettingsDep,
    admin_context,
)
from ...core.envelope import SuccessEnvelope
from ...core.logging import get_logger
from ...core.permissions import Permission, has_permission
from ...schemas.banner import BannerCreate, BannerOut, BannerUpdate
from ...services.banner_service import BannerService
from ...services.image_upload import read_validated_upload

router = APIRouter(prefix="/banners", tags=["banners"])
logger = get_logger(__name__)


def get_banner_service(session: DbSessionDep) -> BannerService:
    return BannerService(session)


BannerServiceDep = Annotated[BannerService, Depends(get_banner_service)]

BannerWriteDep = Annotated[AdminContext, Depends(admin_context(Permission.OFFERS_MANAGE))]

BannerIdPath = Annotated[
    uuid.UUID,
    Path(description="Banner id. A non-UUID value is a 422, not a 404."),
]


class SingleBanner(BaseModel):
    banner: BannerOut


class BannerList(BaseModel):
    banners: list[BannerOut]
    total: int


@router.get("", response_model=SuccessEnvelope[BannerList], summary="List banners")
async def list_banners(
    service: BannerServiceDep,
    include_inactive: Annotated[
        bool,
        Query(description="Include hidden banners. Requires the admin role."),
    ] = False,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[BannerList]:
    """Banners in display order for the homepage carousel.

    ``include_inactive`` only takes effect for an authenticated admin; for
    anyone else the flag is ignored and active banners are returned, so the
    parameter cannot be used to reveal hidden slides.
    """
    can_manage = has_permission(viewer, Permission.OFFERS_MANAGE)
    banners = await service.list_banners(include_inactive=include_inactive and can_manage)
    return SuccessEnvelope[BannerList](
        message="Banners retrieved successfully",
        data=BannerList(
            banners=[BannerOut.from_entity(banner) for banner in banners],
            total=len(banners),
        ),
    )


@router.get(
    "/{banner_id}",
    response_model=SuccessEnvelope[SingleBanner],
    summary="Fetch one banner",
)
async def get_banner(
    banner_id: BannerIdPath,
    service: BannerServiceDep,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[SingleBanner]:
    can_manage = has_permission(viewer, Permission.OFFERS_MANAGE)
    banner = await service.get_by_id(banner_id, include_inactive=can_manage)
    return SuccessEnvelope[SingleBanner](
        message="Banner retrieved",
        data=SingleBanner(banner=BannerOut.from_entity(banner)),
    )


@router.post(
    "/{banner_id}/image",
    response_model=SuccessEnvelope[SingleBanner],
    summary="Upload a banner image",
)
async def upload_banner_image(
    banner_id: BannerIdPath,
    service: BannerServiceDep,
    storage: ImageStorageDep,
    settings: SettingsDep,
    actor: BannerWriteDep,
    file: Annotated[UploadFile, File(description="JPG, PNG, WEBP or GIF.")],
) -> SuccessEnvelope[SingleBanner]:
    """Store an image and use it as the banner's slide artwork."""
    banner = await service.get_by_id(banner_id, include_inactive=True)
    data, extension, content_type = await read_validated_upload(file, settings)
    stored = await storage.save(
        data,
        filename=f"image{extension}",
        content_type=content_type,
        folder="banners",
    )
    try:
        banner = await service.update(
            banner.id, BannerUpdate(image_url=stored.url)
        )
    except Exception:
        # Do not leave an orphaned object behind if the database write fails.
        try:
            await storage.delete(stored.key)
        except Exception:  # noqa: BLE001 - best-effort cleanup
            logger.warning("banner.image_cleanup_failed", key=stored.key)
        raise

    await actor.record(
        "banner.image_uploaded",
        "banner",
        str(banner.id),
        {"url": stored.url},
    )
    return SuccessEnvelope[SingleBanner](
        message="Banner image uploaded successfully",
        data=SingleBanner(banner=BannerOut.from_entity(banner)),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[SingleBanner],
    summary="Create a banner",
)
async def create_banner(
    payload: BannerCreate,
    service: BannerServiceDep,
    actor: BannerWriteDep,
) -> SuccessEnvelope[SingleBanner]:
    """Create a banner slide. ``image_url`` is required."""
    banner = await service.create(payload)
    await actor.record("banner.created", "banner", str(banner.id), {"title": banner.title})
    return SuccessEnvelope[SingleBanner](
        message="Banner created successfully",
        data=SingleBanner(banner=BannerOut.from_entity(banner)),
    )


@router.put(
    "/{banner_id}",
    response_model=SuccessEnvelope[SingleBanner],
    summary="Replace a banner",
)
async def replace_banner(
    banner_id: BannerIdPath,
    payload: BannerUpdate,
    service: BannerServiceDep,
    actor: BannerWriteDep,
) -> SuccessEnvelope[SingleBanner]:
    """Update a banner. Only fields present in the body are changed."""
    banner = await service.update(banner_id, payload)
    await actor.record("banner.replaced", "banner", str(banner.id), {"title": banner.title})
    return SuccessEnvelope[SingleBanner](
        message="Banner updated successfully",
        data=SingleBanner(banner=BannerOut.from_entity(banner)),
    )


@router.patch(
    "/{banner_id}",
    response_model=SuccessEnvelope[SingleBanner],
    summary="Partially update a banner",
)
async def patch_banner(
    banner_id: BannerIdPath,
    payload: BannerUpdate,
    service: BannerServiceDep,
    actor: BannerWriteDep,
) -> SuccessEnvelope[SingleBanner]:
    """Only fields present in the body are changed."""
    banner = await service.update(banner_id, payload)
    await actor.record(
        "banner.updated",
        "banner",
        str(banner.id),
        {"fields": sorted(payload.model_dump(exclude_unset=True).keys())},
    )
    return SuccessEnvelope[SingleBanner](
        message="Banner updated successfully",
        data=SingleBanner(banner=BannerOut.from_entity(banner)),
    )


@router.delete(
    "/{banner_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a banner",
)
async def delete_banner(
    banner_id: BannerIdPath, service: BannerServiceDep, actor: BannerWriteDep
) -> SuccessEnvelope[None]:
    """Hard delete. Inactive banners can be deleted too."""
    await service.delete(banner_id)
    await actor.record("banner.deleted", "banner", str(banner_id))
    return SuccessEnvelope[None](message="Banner deleted successfully", data=None)
