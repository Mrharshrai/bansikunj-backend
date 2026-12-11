"""Category endpoints.

Reading is public and only ever returns active categories. Writing requires the
``categories:manage`` permission, applied by a reusable dependency rather than
by inspecting the user inside the handler.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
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
from ...core.permissions import Permission, has_permission
from ...schemas.category import CategoryCreate, CategoryOut, CategoryUpdate
from ...services.category_service import CategoryService
from ...services.image_upload import read_validated_upload

router = APIRouter(prefix="/categories", tags=["categories"])


def get_category_service(session: DbSessionDep) -> CategoryService:
    return CategoryService(session)


CategoryServiceDep = Annotated[CategoryService, Depends(get_category_service)]

CategoryWriteDep = Annotated[
    AdminContext, Depends(admin_context(Permission.CATEGORIES_MANAGE))
]


class SingleCategory(BaseModel):
    category: CategoryOut


class CategoryList(BaseModel):
    categories: list[CategoryOut]
    total: int


@router.get("", response_model=SuccessEnvelope[CategoryList], summary="List categories")
async def list_categories(
    service: CategoryServiceDep,
    include_inactive: Annotated[
        bool,
        Query(description="Include hidden categories. Requires the admin role."),
    ] = False,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[CategoryList]:
    """Categories in display order, each with the number of active products.

    ``include_inactive`` only takes effect for an authenticated admin; for anyone
    else the flag is ignored and active categories are returned, so the parameter
    cannot be used to reveal hidden categories.
    """
    can_manage = has_permission(viewer, Permission.CATEGORIES_MANAGE)
    rows = await service.list_categories(include_inactive=include_inactive and can_manage)
    return SuccessEnvelope[CategoryList](
        message="Categories retrieved successfully",
        data=CategoryList(
            categories=[
                CategoryOut.from_entity(category, product_count=count)
                for category, count in rows
            ],
            total=len(rows),
        ),
    )


@router.post(
    "/{category_id}/image",
    response_model=SuccessEnvelope[SingleCategory],
    summary="Upload a category image",
)
async def upload_category_image(
    category_id: str,
    service: CategoryServiceDep,
    storage: ImageStorageDep,
    settings: SettingsDep,
    actor: CategoryWriteDep,
    file: Annotated[UploadFile, File(description="JPG, PNG, WEBP or GIF.")],
) -> SuccessEnvelope[SingleCategory]:
    """Store an image and set it as the category's display image."""
    category = await service.get_by_id(category_id)
    data, extension, content_type = await read_validated_upload(file, settings)
    stored = await storage.save(
        data,
        filename=f"image{extension}",
        content_type=content_type,
        folder="categories",
    )
    try:
        category = await service.update(
            category.id, CategoryUpdate(image_url=stored.url)
        )
    except Exception:
        try:
            await storage.delete(stored.key)
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass
        raise

    await actor.record(
        "category.image_uploaded",
        "category",
        str(category.id),
        {"url": stored.url},
    )
    return SuccessEnvelope[SingleCategory](
        message="Category image uploaded successfully",
        data=SingleCategory(
            category=CategoryOut.from_entity(
                category, product_count=await service.product_count(category)
            )
        ),
    )


@router.get(
    "/{slug}",
    response_model=SuccessEnvelope[SingleCategory],
    summary="Fetch one category",
)
async def get_category(
    slug: str, service: CategoryServiceDep
) -> SuccessEnvelope[SingleCategory]:
    category = await service.get_by_slug(slug)
    count = await service.product_count(category)
    return SuccessEnvelope[SingleCategory](
        message="Category retrieved",
        data=SingleCategory(
            category=CategoryOut.from_entity(category, product_count=count)
        ),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[SingleCategory],
    summary="Create a category",
)
async def create_category(
    payload: CategoryCreate,
    service: CategoryServiceDep,
    actor: CategoryWriteDep,
) -> SuccessEnvelope[SingleCategory]:
    """Create a category. The slug is derived from the name unless supplied."""
    category = await service.create(payload)
    await actor.record("category.created", "category", str(category.id), {"name": category.name})
    return SuccessEnvelope[SingleCategory](
        message="Category created successfully",
        data=SingleCategory(category=CategoryOut.from_entity(category)),
    )


@router.put(
    "/{category_id}",
    response_model=SuccessEnvelope[SingleCategory],
    summary="Update a category",
)
async def update_category(
    category_id: str,
    payload: CategoryUpdate,
    service: CategoryServiceDep,
    actor: CategoryWriteDep,
) -> SuccessEnvelope[SingleCategory]:
    category = await service.update(category_id, payload)
    await actor.record("category.replaced", "category", str(category.id), {"name": category.name})
    return SuccessEnvelope[SingleCategory](
        message="Category updated successfully",
        data=SingleCategory(category=CategoryOut.from_entity(category)),
    )


@router.patch(
    "/{category_id}",
    response_model=SuccessEnvelope[SingleCategory],
    summary="Partially update a category",
)
async def patch_category(
    category_id: str,
    payload: CategoryUpdate,
    service: CategoryServiceDep,
    actor: CategoryWriteDep,
) -> SuccessEnvelope[SingleCategory]:
    """Only fields present in the body are changed."""
    category = await service.update(category_id, payload)
    await actor.record(
        "category.updated",
        "category",
        str(category.id),
        {"fields": sorted(payload.model_dump(exclude_unset=True).keys())},
    )
    return SuccessEnvelope[SingleCategory](
        message="Category updated successfully",
        data=SingleCategory(category=CategoryOut.from_entity(category)),
    )


@router.delete(
    "/{category_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a category",
)
async def delete_category(
    category_id: str, service: CategoryServiceDep, actor: CategoryWriteDep
) -> SuccessEnvelope[None]:
    """Hard delete. Refused with 409 while any product still references it."""
    await service.delete(category_id)
    await actor.record("category.deleted", "category", category_id)
    return SuccessEnvelope[None](message="Category deleted successfully", data=None)


@router.post(
    "/{category_id}/deactivate",
    response_model=SuccessEnvelope[SingleCategory],
    summary="Hide a category",
)
async def deactivate_category(
    category_id: str,
    service: CategoryServiceDep,
    actor: CategoryWriteDep,
    force: Annotated[
        bool, Query(description="Hide even if products still reference it.")
    ] = False,
) -> SuccessEnvelope[SingleCategory]:
    """Hide a category without deleting it; use ``force=true`` to override the guard."""
    category = await service.deactivate(category_id, force=force)
    await actor.record("category.deactivated", "category", str(category.id), {"force": force})
    return SuccessEnvelope[SingleCategory](
        message="Category deactivated successfully",
        data=SingleCategory(category=CategoryOut.from_entity(category)),
    )
