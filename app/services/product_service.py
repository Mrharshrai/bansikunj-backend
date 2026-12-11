"""Product catalogue business logic.

The service owns every catalogue rule: which rows a public caller may see, how a
slug is derived, and the cross-field constraints (``mrp`` vs ``price``, category
existence) that cannot be expressed in a Pydantic model because they depend on
the stored row.
"""
from __future__ import annotations

import math
import uuid
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, NotFoundError, ValidationError
from ..core.logging import get_logger
from ..core.slugs import slugify, with_suffix
from ..models.inventory_movement import (
    InventoryMovement,
    InventoryMovementType,
    InventoryReason,
)
from ..models.product import Product
from ..models.product_image import ProductImage
from ..models.user import User
from ..repositories.inventory_repository import InventoryRepository
from ..repositories.product_repository import ProductFilter, ProductRepository
from ..schemas.product import ProductCreate, ProductUpdate, StockAdjustment
from ..schemas.product_image import ProductImageUpdate
from .category_service import CategoryService

logger = get_logger(__name__)

_MAX_SLUG_ATTEMPTS = 50
#: Shown when a product has no gallery image left; matches the storefront asset.
FALLBACK_IMAGE = "/placeholder.svg"


class ProductService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.products = ProductRepository(session)
        self.categories = CategoryService(session)
        self.inventory_repo = InventoryRepository(session)
        #: The movement written by the most recent :meth:`adjust_stock` call.
        #: The inventory endpoint needs the row it just created; returning it
        #: from ``adjust_stock`` would break the existing three-value contract.
        self.last_movement: InventoryMovement | None = None

    # ------------------------------------------------------------------ read
    async def list_products(
        self,
        *,
        filters: ProductFilter,
        sort: str,
        page: int,
        limit: int,
    ) -> tuple[list[Product], int]:
        """One page of products plus the total number of matches."""
        offset = (page - 1) * limit
        return await self.products.list(
            filters=filters, sort=sort, limit=limit, offset=offset
        )

    async def get(
        self, reference: str | uuid.UUID, *, include_inactive: bool = False
    ) -> Product:
        """Fetch a product by id or slug.

        An inactive product is a 404 for the public, so a delisted item cannot be
        discovered by guessing its id.
        """
        product = await self.products.get_by_id_or_slug(
            reference, include_inactive=include_inactive
        )
        if product is None or (not include_inactive and not product.is_active):
            raise NotFoundError("Product not found", error_code="product_not_found")
        return product

    async def tags(self) -> list[str]:
        return await self.products.distinct_tags()

    # ----------------------------------------------------------------- write
    async def create(
        self, payload: ProductCreate, *, performed_by: User | None = None
    ) -> Product:
        values = payload.model_dump()
        category_slug = values.pop("category")
        requested_slug = values.pop("slug", None)

        category = await self.categories.resolve(category_slug)
        if not category.is_active:
            raise ValidationError(
                "Products cannot be added to an inactive category",
                error_code="category_inactive",
            )

        await self._ensure_sku_available(values.get("sku"), exclude_id=None)

        slug = await self._unique_slug(
            requested_slug or slugify(payload.name) or f"product-{uuid.uuid4().hex[:8]}",
            exclude_id=None,
        )
        product = await self.products.create(
            category_id=category.id,
            slug=slug,
            rating=None,
            review_count=0,
            **values,
        )
        reloaded = await self.products.get_by_id(product.id)
        assert reloaded is not None
        if reloaded.stock_quantity > 0:
            await self.inventory_repo.record(
                product=reloaded,
                movement_type=InventoryMovementType.INITIAL,
                reason=InventoryReason.INITIAL,
                previous_quantity=0,
                new_quantity=reloaded.stock_quantity,
                performed_by=performed_by,
                reference_type="product",
                reference_id=str(reloaded.id),
            )
        logger.info(
            "product.created",
            product_id=str(product.id),
            slug=product.slug,
            category_slug=category.slug,
        )
        return reloaded

    async def update(
        self,
        product_id: uuid.UUID | str,
        payload: ProductUpdate,
        *,
        performed_by: User | None = None,
    ) -> Product:
        changes = payload.model_dump(exclude_unset=True)
        if "stock_quantity" in changes:
            # A stock edit through the full product form is still a stock
            # change; hold the same lock as a dedicated adjustment so it cannot
            # overwrite a concurrent order.
            product = await self.products.get_locked_by_id_or_slug(
                product_id, include_inactive=True
            )
            if product is None:
                raise NotFoundError(
                    "Product not found", error_code="product_not_found"
                )
        else:
            product = await self.get(product_id, include_inactive=True)
        previous_stock = product.stock_quantity

        if "category" in changes:
            category_ref = changes.pop("category")
            if category_ref is not None:
                category = await self.categories.resolve(category_ref)
                if not category.is_active:
                    raise ValidationError(
                        "Products cannot be moved into an inactive category",
                        error_code="category_inactive",
                    )
                changes["category_id"] = category.id

        if "slug" in changes:
            requested = changes.pop("slug")
            if requested and requested != product.slug:
                changes["slug"] = await self._unique_slug(
                    requested, exclude_id=product.id
                )

        if "sku" in changes:
            await self._ensure_sku_available(changes["sku"], exclude_id=product.id)

        self._validate_price_pair(product, changes)

        if changes:
            product = await self.products.update(product, **changes)
        if "stock_quantity" in changes and product.stock_quantity != previous_stock:
            await self.inventory_repo.record(
                product=product,
                movement_type=InventoryMovementType.ADJUSTMENT,
                reason=InventoryReason.CORRECTION,
                previous_quantity=previous_stock,
                new_quantity=product.stock_quantity,
                performed_by=performed_by,
                note="Changed through the product form",
                reference_type="product",
                reference_id=str(product.id),
            )
        logger.info("product.updated", product_id=str(product.id), fields=sorted(changes))
        return product

    async def replace(
        self,
        product_id: uuid.UUID | str,
        payload: ProductCreate,
        *,
        performed_by: User | None = None,
    ) -> Product:
        """Full replacement (PUT): every mutable field is taken from the body."""
        current = await self.get(product_id, include_inactive=True)
        full = payload.model_dump(exclude_unset=False)
        for field in ("id", "slug"):
            full.pop(field, None)
        # Fields absent from the body reset to their defaults, so drive the
        # partial updater with an explicit "set" of every replaceable field.
        return await self.update(
            current.id, ProductUpdate(**full), performed_by=performed_by
        )

    async def deactivate(self, product_id: uuid.UUID | str) -> Product:
        product = await self.get(product_id, include_inactive=True)
        if not product.is_active:
            return product
        product = await self.products.deactivate(product)
        logger.info("product.deactivated", product_id=str(product.id), slug=product.slug)
        return product

    # ----------------------------------------------------------------- images
    async def list_images(self, reference: str | uuid.UUID) -> list[ProductImage]:
        product = await self.get(reference, include_inactive=True)
        return await self.products.list_images(product.id)

    async def add_image(
        self,
        reference: str | uuid.UUID,
        *,
        url: str,
        storage_key: str | None,
        alt_text: str | None = None,
        is_primary: bool = False,
        display_order: int | None = None,
    ) -> tuple[Product, ProductImage]:
        """Attach an uploaded image, making it primary when asked or when first."""
        product = await self.get(reference, include_inactive=True)
        existing = await self.products.list_images(product.id)

        make_primary = is_primary or not existing
        if make_primary:
            await self._demote_primary(existing)

        image = ProductImage(
            product_id=product.id,
            url=url,
            storage_key=storage_key,
            alt_text=alt_text,
            is_primary=make_primary,
            display_order=display_order if display_order is not None else len(existing),
        )
        self.session.add(image)
        if make_primary:
            # Keep the legacy cover column in step so the storefront, which has
            # always read ``products.image_url``, needs no change.
            product.image_url = url
        await self.session.flush()
        await self.session.refresh(image)
        logger.info(
            "product.image_added",
            product_id=str(product.id),
            image_id=str(image.id),
            primary=make_primary,
        )
        return product, image

    async def update_image(
        self,
        reference: str | uuid.UUID,
        image_id: str | uuid.UUID,
        payload: ProductImageUpdate,
    ) -> tuple[Product, ProductImage]:
        product = await self.get(reference, include_inactive=True)
        image = await self.products.get_image(product.id, image_id)
        if image is None:
            raise NotFoundError(
                "Image not found", error_code="product_image_not_found"
            )

        changes = payload.model_dump(exclude_unset=True)

        if "alt_text" in changes:
            alt = changes["alt_text"]
            changes["alt_text"] = alt.strip() if alt and alt.strip() else None

        if changes.get("is_primary") is True and not image.is_primary:
            await self._demote_primary(
                await self.products.list_images(product.id), exclude_id=image.id
            )
            image.is_primary = True
            product.image_url = image.url
            changes.pop("is_primary")
        elif changes.get("is_primary") is False and image.is_primary:
            raise ValidationError(
                "At least one image must be primary; mark another image as primary instead",
                error_code="primary_image_required",
            )

        for key, value in changes.items():
            setattr(image, key, value)

        await self.session.flush()
        await self.session.refresh(image)
        logger.info(
            "product.image_updated",
            product_id=str(product.id),
            image_id=str(image.id),
            fields=sorted(changes),
        )
        return product, image

    async def set_primary_image(
        self, reference: str | uuid.UUID, image_id: str | uuid.UUID
    ) -> tuple[Product, ProductImage]:
        """Explicit "make this the cover" action used by the gallery UI."""
        return await self.update_image(
            reference, image_id, ProductImageUpdate(is_primary=True)
        )

    async def remove_image(
        self, reference: str | uuid.UUID, image_id: str | uuid.UUID
    ) -> tuple[Product, str | None]:
        """Delete one gallery row, promoting the next image if it was the cover.

        Returns the removed row's storage key so the caller can delete the
        underlying object after the transaction commits.
        """
        product = await self.get(reference, include_inactive=True)
        image = await self.products.get_image(product.id, image_id)
        if image is None:
            raise NotFoundError(
                "Image not found", error_code="product_image_not_found"
            )

        was_primary = image.is_primary
        storage_key = image.storage_key
        removed_url = image.url
        await self.session.delete(image)
        await self.session.flush()

        remaining = await self.products.list_images(product.id)
        if was_primary:
            if remaining:
                remaining[0].is_primary = True
                product.image_url = remaining[0].url
            else:
                product.image_url = FALLBACK_IMAGE
        await self.session.flush()

        logger.info(
            "product.image_removed",
            product_id=str(product.id),
            image_id=str(image_id),
            url=removed_url,
            promoted=str(remaining[0].id) if was_primary and remaining else None,
        )
        return product, storage_key

    # ------------------------------------------------------------------ stock
    async def adjust_stock(
        self,
        product_id: uuid.UUID | str,
        payload: StockAdjustment,
        *,
        performed_by: User | None = None,
        reason_code: str | None = None,
        note: str | None = None,
    ) -> tuple[Product, int, int]:
        """Change only ``stock_quantity`` and return ``(product, previous, new)``.

        The row is re-read under ``FOR UPDATE`` so this queues behind a
        concurrent order's decrement instead of racing it. Writing a stale
        absolute value would otherwise undo stock that a real order just sold.

        Every change is written to the inventory ledger. ``reason_code`` is the
        machine-readable code the inventory screen sends; the legacy ``reason``
        string is retained as a note when it is not itself a known code.
        """
        self.last_movement = None
        product = await self.products.get_locked_by_id_or_slug(
            product_id, include_inactive=True
        )
        if product is None:
            raise NotFoundError("Product not found", error_code="product_not_found")

        previous = product.stock_quantity
        target = payload.quantity if payload.is_absolute else previous + (payload.delta or 0)

        if target < 0:
            # The column carries a CHECK (stock_quantity >= 0), so letting this
            # through would surface as a 500 IntegrityError. A shortage is a
            # conflict with current state, not a malformed request.
            raise ConflictError(
                f"Cannot remove {abs(target)} units: only {previous} in stock",
                error_code="insufficient_stock",
                details={
                    "stock_quantity": previous,
                    "requested": target,
                    "shortfall": abs(target),
                },
            )

        product = await self.products.update(product, stock_quantity=target)
        delta = target - previous
        if delta:
            reason, note = self._resolve_adjustment_reason(
                payload.reason, reason_code=reason_code, note=note
            )
            movement_type = (
                InventoryMovementType.ADJUSTMENT
                if payload.is_absolute
                else (
                    InventoryMovementType.RESTOCK
                    if delta > 0
                    else InventoryMovementType.REDUCTION
                )
            )
            self.last_movement = await self.inventory_repo.record(
                product=product,
                movement_type=movement_type,
                reason=reason,
                previous_quantity=previous,
                new_quantity=target,
                performed_by=performed_by,
                note=note,
                reference_type="product",
                reference_id=str(product.id),
            )
        logger.info(
            "product.stock_adjusted",
            product_id=str(product.id),
            slug=product.slug,
            previous_quantity=previous,
            new_quantity=target,
            delta=delta,
            reason=payload.reason,
        )
        return product, previous, target

    async def inventory(
        self,
        *,
        low_stock_threshold: int,
        only_low_stock: bool,
        only_out_of_stock: bool,
        include_inactive: bool,
        page: int,
        limit: int,
    ) -> tuple[list[Product], int, dict[str, int]]:
        """One page of the stock report, its total, and the catalogue tallies."""
        offset = (page - 1) * limit
        products, total = await self.products.list_for_inventory(
            low_stock_threshold=low_stock_threshold,
            only_low_stock=only_low_stock,
            only_out_of_stock=only_out_of_stock,
            include_inactive=include_inactive,
            limit=limit,
            offset=offset,
        )
        return products, total, await self.products.stock_counts(
            low_stock_threshold=low_stock_threshold
        )

    # --------------------------------------------------------------- internal
    @staticmethod
    def _resolve_adjustment_reason(
        legacy_reason: str | None,
        *,
        reason_code: str | None,
        note: str | None,
    ) -> tuple[InventoryReason, str | None]:
        """Prefer the structured code; keep unknown legacy text as a note."""
        candidate = (reason_code or legacy_reason or "").strip().lower()
        try:
            reason = InventoryReason(candidate)
        except ValueError:
            reason = InventoryReason.OTHER
            if note is None and legacy_reason and legacy_reason.strip():
                note = legacy_reason.strip()[:255]
        return reason, note

    async def _ensure_sku_available(
        self, sku: str | None, *, exclude_id: uuid.UUID | None
    ) -> None:
        if not sku:
            return
        if await self.products.sku_exists(sku, exclude_id=exclude_id):
            raise ConflictError(
                "This SKU is already in use",
                error_code="sku_taken",
                details={"sku": sku},
            )

    async def _demote_primary(
        self,
        images: list[ProductImage],
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> None:
        """Clear the current primary (except ``exclude_id``) and flush.

        Flushing before promoting a different row matters: the partial unique
        index allows only one primary per product, and an INSERT/UPDATE that sets
        the new primary before the old one is cleared would violate it.
        """
        changed = False
        for image in images:
            if image.is_primary and (exclude_id is None or image.id != exclude_id):
                image.is_primary = False
                changed = True
        if changed:
            await self.session.flush()

    def _validate_price_pair(
        self, product: Product, changes: dict[str, object]
    ) -> None:
        """Reject an update that would leave ``mrp`` below ``price``.

        The incoming value and the stored value are combined first, so lowering
        ``price`` below an existing ``mrp`` is caught as well as sending a bad
        ``mrp`` explicitly.
        """
        if "price" not in changes and "mrp" not in changes:
            return
        new_price = changes.get("price", product.price)
        new_mrp = changes.get("mrp", product.mrp)
        if new_price is None or new_mrp is None:
            return
        price = Decimal(str(new_price))
        mrp = Decimal(str(new_mrp))
        if mrp < price:
            raise ValidationError(
                "mrp must be greater than or equal to price",
                error_code="mrp_below_price",
                details={"price": str(price), "mrp": str(mrp)},
            )

    async def _unique_slug(self, base: str, *, exclude_id: uuid.UUID | None) -> str:
        candidate = base
        for attempt in range(1, _MAX_SLUG_ATTEMPTS + 1):
            if not await self.products.slug_exists(candidate, exclude_id=exclude_id):
                return candidate
            candidate = with_suffix(base, attempt + 1)
        raise ValidationError(
            "Could not derive a unique slug; supply one explicitly",
            error_code="slug_exhausted",
        )

    @staticmethod
    def page_count(total: int, limit: int) -> int:
        return max(1, math.ceil(total / limit)) if total else 0


__all__ = ["ProductService"]
