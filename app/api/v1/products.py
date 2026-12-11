"""Product endpoints.

Route order matters: ``/products/tags`` is registered *before*
``/products/{reference}`` so the literal path is not swallowed by the
parameterised route (a product slug could legitimately be ``tags``).
"""
from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status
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
from ...core.exceptions import ValidationError
from ...core.logging import get_logger
from ...core.permissions import Permission, has_permission
from ...repositories.product_repository import ProductFilter
from ...schemas.product import (
    InventoryItem,
    InventoryPage,
    ProductCreate,
    ProductOut,
    ProductPage,
    ProductUpdate,
    SortOption,
    StockAdjustment,
)
from ...schemas.product_image import (
    ProductImageList,
    ProductImageOut,
    ProductImageUpdate,
)
from ...services.image_upload import read_validated_upload
from ...services.product_service import ProductService

router = APIRouter(prefix="/products", tags=["products"])
logger = get_logger(__name__)


def get_product_service(session: DbSessionDep) -> ProductService:
    return ProductService(session)


ProductServiceDep = Annotated[ProductService, Depends(get_product_service)]
InventoryDep = Annotated[AdminContext, Depends(admin_context(Permission.INVENTORY_VIEW))]
ProductWriteDep = Annotated[AdminContext, Depends(admin_context(Permission.PRODUCTS_MANAGE))]
StockDep = Annotated[AdminContext, Depends(admin_context(Permission.INVENTORY_MANAGE))]


class SingleProduct(BaseModel):
    product: ProductOut


class SingleImage(BaseModel):
    image: ProductImageOut


class StockAdjustmentResult(BaseModel):
    product: ProductOut
    previous_quantity: int
    new_quantity: int
    delta: int
    reason: str | None = None


class TagList(BaseModel):
    tags: list[str]
    total: int


def _money(value: str | None, field: str) -> Decimal | None:
    """Parse an optional price filter, reporting a clean 422 for junk input."""
    if value is None or value == "":
        return None
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(
            f"{field} must be a decimal number",
            error_code="validation_error",
            details={"field": field, "value": value},
        ) from exc


# NOTE: /tags must be declared before /{reference}.
@router.get("/tags", response_model=SuccessEnvelope[TagList], summary="List all tags")
async def list_tags(service: ProductServiceDep) -> SuccessEnvelope[TagList]:
    """Every tag used by an active product, for building filter controls."""
    tags = await service.tags()
    return SuccessEnvelope[TagList](
        message="Tags retrieved successfully", data=TagList(tags=tags, total=len(tags))
    )


# NOTE: /inventory must be declared before /{reference} for the same reason.
@router.get(
    "/inventory",
    response_model=SuccessEnvelope[InventoryPage],
    summary="Stock report (admin)",
)
async def list_inventory(
    service: ProductServiceDep,
    _: InventoryDep,
    low_stock_threshold: Annotated[
        int, Query(ge=0, le=10_000_000, description="Units at or below which stock is 'low'.")
    ] = 10,
    low_stock: Annotated[
        bool, Query(description="Only rows in the low-stock band (1..threshold).")
    ] = False,
    out_of_stock: Annotated[
        bool, Query(description="Only rows at zero units.")
    ] = False,
    include_inactive: Annotated[
        bool, Query(description="Include delisted products.")
    ] = False,
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    limit: Annotated[int, Query(ge=1, le=100, description="Items per page.")] = 20,
) -> SuccessEnvelope[InventoryPage]:
    """Products with their real quantities, scarcest first.

    Unlike the public listing, this exposes ``stock_quantity`` instead of just
    ``in_stock``, because deciding what to reorder needs the number. The
    ``out_of_stock`` and ``low_stock`` tallies cover the whole active catalogue
    rather than the current page.
    """
    if low_stock and out_of_stock:
        raise ValidationError(
            "low_stock and out_of_stock are mutually exclusive",
            error_code="validation_error",
        )

    products, total, counts = await service.inventory(
        low_stock_threshold=low_stock_threshold,
        only_low_stock=low_stock,
        only_out_of_stock=out_of_stock,
        include_inactive=include_inactive,
        page=page,
        limit=limit,
    )
    return SuccessEnvelope[InventoryPage](
        message="Stock report retrieved successfully",
        data=InventoryPage(
            products=[
                InventoryItem(
                    id=product.id,
                    name=product.name,
                    slug=product.slug,
                    category=product.category.slug if product.category else None,
                    image_url=product.image_url,
                    price=product.price,
                    stock_quantity=product.stock_quantity,
                    in_stock=product.in_stock,
                    is_active=product.is_active,
                    is_low_stock=0 < product.stock_quantity <= low_stock_threshold,
                )
                for product in products
            ],
            total=total,
            page=page,
            limit=limit,
            pages=ProductService.page_count(total, limit),
            low_stock_threshold=low_stock_threshold,
            out_of_stock=counts["out_of_stock"],
            low_stock=counts["low_stock"],
            in_stock=counts["in_stock"],
        ),
    )


@router.get(
    "", response_model=SuccessEnvelope[ProductPage], summary="Browse the catalogue"
)
async def list_products(
    service: ProductServiceDep,
    q: Annotated[str | None, Query(description="Substring match on name, description or tag.")] = None,
    category: Annotated[str | None, Query(description="Category slug.")] = None,
    tag: Annotated[str | None, Query(description="Exact tag match.")] = None,
    min_price: Annotated[str | None, Query(description="Inclusive lower price bound.")] = None,
    max_price: Annotated[str | None, Query(description="Inclusive upper price bound.")] = None,
    is_best_seller: Annotated[bool | None, Query(description="Only best sellers.")] = None,
    is_featured: Annotated[bool | None, Query(description="Only featured products.")] = None,
    in_stock: Annotated[bool | None, Query(description="Filter by availability.")] = None,
    include_inactive: Annotated[
        bool,
        Query(description="Include delisted products. Requires catalogue admin rights."),
    ] = False,
    sort: Annotated[SortOption, Query(description="Result ordering.")] = "popular",
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    limit: Annotated[int, Query(ge=1, le=100, description="Items per page.")] = 20,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[ProductPage]:
    """Paginated, filtered, sorted product listing.

    Only active products are returned unless an admin asks for delisted ones.
    The total reflects the filters, not the page, so a client can compute the
    number of pages.
    """
    can_view_inactive = has_permission(viewer, Permission.PRODUCTS_VIEW)
    low = _money(min_price, "min_price")
    high = _money(max_price, "max_price")
    if low is not None and high is not None and low > high:
        raise ValidationError(
            "min_price cannot be greater than max_price",
            error_code="validation_error",
            details={"min_price": str(low), "max_price": str(high)},
        )

    filters = ProductFilter(
        q=(q or "").strip() or None,
        category_slug=(category or "").strip() or None,
        tag=(tag or "").strip() or None,
        min_price=low,
        max_price=high,
        is_best_seller=is_best_seller,
        is_featured=is_featured,
        in_stock=in_stock,
        include_inactive=include_inactive and can_view_inactive,
    )
    products, total = await service.list_products(
        filters=filters, sort=sort, page=page, limit=limit
    )
    return SuccessEnvelope[ProductPage](
        message="Products retrieved successfully",
        data=ProductPage(
            products=[ProductOut.from_entity(p) for p in products],
            total=total,
            page=page,
            limit=limit,
            pages=service.page_count(total, limit),
            sort=sort,
            filters={
                k: v
                for k, v in {
                    "q": filters.q,
                    "category": filters.category_slug,
                    "tag": filters.tag,
                    "min_price": str(low) if low is not None else None,
                    "max_price": str(high) if high is not None else None,
                    "is_best_seller": filters.is_best_seller,
                    "is_featured": filters.is_featured,
                    "in_stock": filters.in_stock,
                    "include_inactive": filters.include_inactive or None,
                }.items()
                if v is not None
            },
        ),
    )


@router.get(
    "/{reference}/images",
    response_model=SuccessEnvelope[ProductImageList],
    summary="List a product's gallery images",
)
async def list_product_images(
    reference: str,
    service: ProductServiceDep,
    include_inactive: Annotated[
        bool, Query(description="Allow fetching images for a delisted product.")
    ] = False,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[ProductImageList]:
    """Gallery images in display order. The public may only read active products."""
    can_view_inactive = has_permission(viewer, Permission.PRODUCTS_VIEW)
    product = await service.get(
        reference, include_inactive=include_inactive and can_view_inactive
    )
    images = await service.list_images(product.id)
    return SuccessEnvelope[ProductImageList](
        message="Product images retrieved successfully",
        data=ProductImageList(
            images=[ProductImageOut.from_entity(image) for image in images],
            total=len(images),
        ),
    )


@router.post(
    "/{reference}/images",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[SingleImage],
    summary="Upload a product gallery image",
)
async def upload_product_image(
    reference: str,
    service: ProductServiceDep,
    storage: ImageStorageDep,
    settings: SettingsDep,
    actor: ProductWriteDep,
    file: Annotated[UploadFile, File(description="JPG, PNG, WEBP or GIF.")],
    alt_text: Annotated[str | None, Form(max_length=255)] = None,
    is_primary: Annotated[bool, Form(description="Use as the product cover.")] = False,
    display_order: Annotated[int | None, Form(ge=0, le=100_000)] = None,
) -> SuccessEnvelope[SingleImage]:
    """Validate, store, and attach an image.

    The first image for a product becomes primary automatically; the legacy
    ``products.image_url`` cover is updated whenever a primary is created, so the
    storefront needs no special case.
    """
    product = await service.get(reference, include_inactive=True)
    data, extension, content_type = await read_validated_upload(file, settings)
    stored = await storage.save(
        data,
        filename=f"image{extension}",
        content_type=content_type,
        folder="products",
    )
    try:
        _, image = await service.add_image(
            product.id,
            url=stored.url,
            storage_key=stored.key,
            alt_text=alt_text,
            is_primary=is_primary,
            display_order=display_order,
        )
    except Exception:
        # Do not leave an orphaned object behind if the database write fails.
        try:
            await storage.delete(stored.key)
        except Exception:  # noqa: BLE001 - best-effort cleanup
            logger.warning("product.image_cleanup_failed", key=stored.key)
        raise

    await actor.record(
        "product.image_uploaded",
        "product",
        str(product.id),
        {"image_id": str(image.id), "primary": image.is_primary},
    )
    return SuccessEnvelope[SingleImage](
        message="Image uploaded successfully",
        data=SingleImage(image=ProductImageOut.from_entity(image)),
    )


@router.patch(
    "/{reference}/images/{image_id}",
    response_model=SuccessEnvelope[SingleImage],
    summary="Update a gallery image",
)
async def update_product_image(
    reference: str,
    image_id: uuid.UUID,
    payload: ProductImageUpdate,
    service: ProductServiceDep,
    actor: ProductWriteDep,
) -> SuccessEnvelope[SingleImage]:
    """Change alt text, display order, or mark the image primary."""
    _, image = await service.update_image(reference, image_id, payload)
    await actor.record(
        "product.image_updated",
        "product",
        str(image.product_id),
        {"image_id": str(image.id), "fields": sorted(payload.model_dump(exclude_unset=True))},
    )
    return SuccessEnvelope[SingleImage](
        message="Image updated successfully",
        data=SingleImage(image=ProductImageOut.from_entity(image)),
    )


@router.post(
    "/{reference}/images/{image_id}/primary",
    response_model=SuccessEnvelope[SingleImage],
    summary="Make an image the product cover",
)
async def set_primary_product_image(
    reference: str,
    image_id: uuid.UUID,
    service: ProductServiceDep,
    actor: ProductWriteDep,
) -> SuccessEnvelope[SingleImage]:
    _, image = await service.set_primary_image(reference, image_id)
    await actor.record(
        "product.image_primary_set",
        "product",
        str(image.product_id),
        {"image_id": str(image.id)},
    )
    return SuccessEnvelope[SingleImage](
        message="Primary image updated successfully",
        data=SingleImage(image=ProductImageOut.from_entity(image)),
    )


@router.delete(
    "/{reference}/images/{image_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a gallery image",
)
async def delete_product_image(
    reference: str,
    image_id: uuid.UUID,
    service: ProductServiceDep,
    storage: ImageStorageDep,
    actor: ProductWriteDep,
) -> SuccessEnvelope[None]:
    """Delete an image; if it was primary the next one is promoted automatically."""
    product, storage_key = await service.remove_image(reference, image_id)
    if storage_key:
        try:
            await storage.delete(storage_key)
        except Exception:  # noqa: BLE001 - a stale object must not fail the delete
            logger.warning("product.image_delete_failed", key=storage_key)
    await actor.record(
        "product.image_deleted",
        "product",
        str(product.id),
        {"image_id": str(image_id)},
    )
    return SuccessEnvelope[None](
        message="Image deleted successfully", data=None
    )


@router.get(
    "/{reference}",
    response_model=SuccessEnvelope[SingleProduct],
    summary="Fetch one product",
)
async def get_product(
    reference: Annotated[
        str,
        Path(description="Product UUID or slug, e.g. 'belgian-dark-chunk'."),
    ],
    service: ProductServiceDep,
    include_inactive: Annotated[
        bool,
        Query(description="Fetch a delisted product. Requires catalogue admin rights."),
    ] = False,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[SingleProduct]:
    """Fetch a product by id or slug.

    An inactive product returns 404 for the public, so a delisted item cannot be
    discovered by guessing its id; admins opt in with ``include_inactive``.
    """
    can_view_inactive = has_permission(viewer, Permission.PRODUCTS_VIEW)
    product = await service.get(
        reference, include_inactive=include_inactive and can_view_inactive
    )
    return SuccessEnvelope[SingleProduct](
        message="Product retrieved",
        data=SingleProduct(product=ProductOut.from_entity(product)),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[SingleProduct],
    summary="Create a product",
)
async def create_product(
    payload: ProductCreate, service: ProductServiceDep, actor: ProductWriteDep
) -> SuccessEnvelope[SingleProduct]:
    """Create a product. ``category`` is a slug; ``slug`` is derived if omitted."""
    product = await service.create(payload, performed_by=actor.user)
    await actor.record("product.created", "product", str(product.id), {"name": product.name})
    return SuccessEnvelope[SingleProduct](
        message="Product created successfully",
        data=SingleProduct(product=ProductOut.from_entity(product)),
    )


@router.put(
    "/{reference}",
    response_model=SuccessEnvelope[SingleProduct],
    summary="Replace a product",
)
async def replace_product(
    reference: str, payload: ProductCreate, service: ProductServiceDep, actor: ProductWriteDep
) -> SuccessEnvelope[SingleProduct]:
    """Full replacement: every field is taken from the body, defaults included."""
    product = await service.replace(reference, payload, performed_by=actor.user)
    await actor.record("product.replaced", "product", str(product.id), {"name": product.name})
    return SuccessEnvelope[SingleProduct](
        message="Product updated successfully",
        data=SingleProduct(product=ProductOut.from_entity(product)),
    )


@router.patch(
    "/{reference}",
    response_model=SuccessEnvelope[SingleProduct],
    summary="Partially update a product",
)
async def patch_product(
    reference: str, payload: ProductUpdate, service: ProductServiceDep, actor: ProductWriteDep
) -> SuccessEnvelope[SingleProduct]:
    """Only fields present in the body are changed."""
    product = await service.update(reference, payload, performed_by=actor.user)
    await actor.record(
        "product.updated",
        "product",
        str(product.id),
        {"fields": sorted(payload.model_dump(exclude_unset=True).keys())},
    )
    return SuccessEnvelope[SingleProduct](
        message="Product updated successfully",
        data=SingleProduct(product=ProductOut.from_entity(product)),
    )


@router.patch(
    "/{reference}/stock",
    response_model=SuccessEnvelope[StockAdjustmentResult],
    summary="Adjust stock (admin)",
)
async def adjust_product_stock(
    reference: str, payload: StockAdjustment, service: ProductServiceDep, actor: StockDep
) -> SuccessEnvelope[StockAdjustmentResult]:
    """Change a product's quantity without touching any other field.

    Send ``delta`` for a relative movement (``{"delta": 50}`` for a delivery,
    ``{"delta": -2}`` for damage) or ``quantity`` to set an absolute count. A
    delta that would push stock below zero is a 409, not a silent clamp.

    Unlike ``PATCH /products/{reference}``, this cannot overwrite a concurrent
    edit to the price or description, which is what made editing stock through
    the full product form unsafe.
    """
    product, previous, new = await service.adjust_stock(
        reference, payload, performed_by=actor.user
    )
    await actor.record(
        "product.stock_adjusted",
        "product",
        str(product.id),
        {"previous_quantity": previous, "new_quantity": new, "reason": payload.reason},
    )
    return SuccessEnvelope[StockAdjustmentResult](
        message="Stock updated successfully",
        data=StockAdjustmentResult(
            product=ProductOut.from_entity(product),
            previous_quantity=previous,
            new_quantity=new,
            delta=new - previous,
            reason=payload.reason,
        ),
    )


@router.delete(
    "/{reference}",
    response_model=SuccessEnvelope[None],
    summary="Delist a product",
)
async def delete_product(
    reference: str, service: ProductServiceDep, actor: ProductWriteDep
) -> SuccessEnvelope[None]:
    """Delist a product (soft delete).

    The row is kept so historical orders keep referring to a real product; it
    disappears from every public listing immediately.
    """
    product = await service.deactivate(reference)
    await actor.record("product.delisted", "product", str(product.id), {"name": product.name})
    return SuccessEnvelope[None](message="Product delisted successfully", data=None)


__all__ = ["router"]
