"""Product/category management: SKUs, flags, ordering and image uploads."""
from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_image_storage_dependency
from app.main import app
from app.services.image_storage import StoredImage
from tests.conftest import make_banner, make_category, make_product, product_payload

pytestmark = pytest.mark.asyncio

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 48
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 48


class FakeStorage:
    """In-memory :class:`ImageStorage` so tests never touch disk or Cloudinary."""

    def __init__(self) -> None:
        self.saved: list[StoredImage] = []
        self.deleted: list[str] = []

    async def save(
        self, data: bytes, *, filename: str, content_type: str, folder: str
    ) -> StoredImage:
        suffix = filename.rsplit(".", 1)[-1]
        key = f"{folder}/{uuid.uuid4().hex}.{suffix}"
        stored = StoredImage(
            url=f"/media/{key}",
            key=key,
            filename=filename,
            content_type=content_type,
            size=len(data),
        )
        self.saved.append(stored)
        return stored

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


@pytest.fixture
def fake_storage() -> FakeStorage:
    storage = FakeStorage()
    app.dependency_overrides[get_image_storage_dependency] = lambda: storage
    try:
        yield storage
    finally:
        app.dependency_overrides.pop(get_image_storage_dependency, None)


async def create_product(
    client: AsyncClient, headers: dict[str, str], category_slug: str, **overrides
) -> dict:
    response = await client.post(
        "/api/v1/products",
        json=product_payload(category_slug, **overrides),
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["product"]


async def upload_image(
    client: AsyncClient,
    headers: dict[str, str],
    product_id: str,
    *,
    data: bytes = JPEG,
    filename: str = "cake.jpg",
    content_type: str = "image/jpeg",
    **form: str,
) -> dict:
    files = {"file": (filename, data, content_type)}
    response = await client.post(
        f"/api/v1/products/{product_id}/images",
        headers=headers,
        files=files,
        data=form,
    )
    return response


# ---------------------------------------------------------------------------
#  SKU + flags + ordering
# ---------------------------------------------------------------------------


async def test_create_product_normalises_sku_and_flags(
    client: AsyncClient, category, admin_headers: dict[str, str]
) -> None:
    product = await create_product(
        client,
        admin_headers,
        category.slug,
        sku=" choc-001 ",
        is_featured=True,
        display_order=5,
    )
    assert product["sku"] == "CHOC-001"
    assert product["is_featured"] is True
    assert product["display_order"] == 5
    assert product["images"] == []


async def test_duplicate_sku_is_a_conflict(
    client: AsyncClient, category, admin_headers: dict[str, str]
) -> None:
    await create_product(client, admin_headers, category.slug, sku="DUP-1", name="One")
    response = await client.post(
        "/api/v1/products",
        json=product_payload(category.slug, name="Two", sku="dup-1"),
        headers=admin_headers,
    )
    assert response.status_code == 409
    assert response.json()["error_code"] == "sku_taken"


async def test_sku_can_be_cleared_and_conflicts_on_update(
    client: AsyncClient, category, admin_headers: dict[str, str]
) -> None:
    first = await create_product(
        client, admin_headers, category.slug, sku="A-1", name="Alpha"
    )
    second = await create_product(
        client, admin_headers, category.slug, sku="B-1", name="Beta"
    )

    conflict = await client.patch(
        f"/api/v1/products/{second['id']}",
        json={"sku": "A-1"},
        headers=admin_headers,
    )
    assert conflict.status_code == 409

    cleared = await client.patch(
        f"/api/v1/products/{first['id']}",
        json={"sku": None},
        headers=admin_headers,
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["product"]["sku"] is None


async def test_search_matches_sku_and_featured_filter(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    category = await make_category(session)
    await make_product(
        session, category, name="Sku Match", sku="SKU-ABC-1", is_featured=True
    )
    await make_product(session, category, name="Other", sku="SKU-ZZZ-9")

    by_sku = await client.get("/api/v1/products", params={"q": "abc-1"})
    names = [p["name"] for p in by_sku.json()["data"]["products"]]
    assert names == ["Sku Match"]

    featured = await client.get("/api/v1/products", params={"is_featured": "true"})
    assert [p["name"] for p in featured.json()["data"]["products"]] == ["Sku Match"]


async def test_manual_sort_uses_display_order(
    client: AsyncClient, session: AsyncSession
) -> None:
    category = await make_category(session)
    await make_product(session, category, name="Second", display_order=2)
    await make_product(session, category, name="First", display_order=1)

    response = await client.get("/api/v1/products", params={"sort": "manual"})
    assert [p["name"] for p in response.json()["data"]["products"]] == [
        "First",
        "Second",
    ]


async def test_inactive_products_are_admin_only(
    client: AsyncClient,
    session: AsyncSession,
    admin_headers: dict[str, str],
    customer_headers: dict[str, str],
) -> None:
    category = await make_category(session)
    hidden = await make_product(session, category, is_active=False, name="Hidden")
    hidden_id, hidden_slug = hidden.id, hidden.slug

    public = await client.get("/api/v1/products")
    assert hidden_slug not in [p["slug"] for p in public.json()["data"]["products"]]

    admin = await client.get(
        "/api/v1/products",
        params={"include_inactive": "true"},
        headers=admin_headers,
    )
    assert hidden_slug in [p["slug"] for p in admin.json()["data"]["products"]]

    customer = await client.get(
        "/api/v1/products",
        params={"include_inactive": "true"},
        headers=customer_headers,
    )
    assert hidden_slug not in [p["slug"] for p in customer.json()["data"]["products"]]

    assert (await client.get(f"/api/v1/products/{hidden_id}")).status_code == 404
    allowed = await client.get(
        f"/api/v1/products/{hidden_id}",
        params={"include_inactive": "true"},
        headers=admin_headers,
    )
    assert allowed.status_code == 200


# ---------------------------------------------------------------------------
#  Product gallery
# ---------------------------------------------------------------------------


async def test_gallery_upload_promote_and_delete(
    client: AsyncClient,
    category,
    admin_headers: dict[str, str],
    fake_storage: FakeStorage,
) -> None:
    product = await create_product(client, admin_headers, category.slug)
    product_id = product["id"]

    first = await upload_image(
        client, admin_headers, product_id, alt_text="Front", is_primary="true"
    )
    assert first.status_code == 201, first.text
    first_image = first.json()["data"]["image"]
    assert first_image["is_primary"] is True
    assert first_image["alt_text"] == "Front"

    second = await upload_image(client, admin_headers, product_id)
    assert second.status_code == 201, second.text
    second_image = second.json()["data"]["image"]
    assert second_image["is_primary"] is False

    detail = await client.get(f"/api/v1/products/{product_id}")
    assert detail.json()["data"]["product"]["image_url"] == first_image["url"]
    assert len(detail.json()["data"]["product"]["images"]) == 2

    promoted = await client.post(
        f"/api/v1/products/{product_id}/images/{second_image['id']}/primary",
        headers=admin_headers,
    )
    assert promoted.status_code == 200
    assert promoted.json()["data"]["image"]["is_primary"] is True

    detail = await client.get(f"/api/v1/products/{product_id}")
    assert detail.json()["data"]["product"]["image_url"] == second_image["url"]
    states = {
        image["id"]: image["is_primary"]
        for image in detail.json()["data"]["product"]["images"]
    }
    assert states == {first_image["id"]: False, second_image["id"]: True}

    patched = await client.patch(
        f"/api/v1/products/{product_id}/images/{first_image['id']}",
        json={"alt_text": "Back", "display_order": 4},
        headers=admin_headers,
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["image"]["alt_text"] == "Back"
    assert patched.json()["data"]["image"]["display_order"] == 4

    removed_primary = await client.delete(
        f"/api/v1/products/{product_id}/images/{second_image['id']}",
        headers=admin_headers,
    )
    assert removed_primary.status_code == 200
    detail = await client.get(f"/api/v1/products/{product_id}")
    assert detail.json()["data"]["product"]["image_url"] == first_image["url"]
    assert [img["id"] for img in detail.json()["data"]["product"]["images"]] == [
        first_image["id"]
    ]

    removed_last = await client.delete(
        f"/api/v1/products/{product_id}/images/{first_image['id']}",
        headers=admin_headers,
    )
    assert removed_last.status_code == 200
    detail = await client.get(f"/api/v1/products/{product_id}")
    assert detail.json()["data"]["product"]["images"] == []
    assert detail.json()["data"]["product"]["image_url"] == "/placeholder.svg"
    assert fake_storage.deleted == [second_image["url"].removeprefix("/media/"), first_image["url"].removeprefix("/media/")]


async def test_first_gallery_image_becomes_primary_without_flag(
    client: AsyncClient, category, admin_headers: dict[str, str], fake_storage
) -> None:
    product = await create_product(client, admin_headers, category.slug)
    response = await upload_image(client, admin_headers, product["id"])
    assert response.status_code == 201
    assert response.json()["data"]["image"]["is_primary"] is True


async def test_unsetting_primary_is_rejected(
    client: AsyncClient, category, admin_headers: dict[str, str], fake_storage
) -> None:
    product = await create_product(client, admin_headers, category.slug)
    image = (await upload_image(client, admin_headers, product["id"])).json()["data"][
        "image"
    ]
    response = await client.patch(
        f"/api/v1/products/{product['id']}/images/{image['id']}",
        json={"is_primary": False},
        headers=admin_headers,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "primary_image_required"


async def test_upload_requires_manage_permission(
    client: AsyncClient, category, admin_headers, customer_headers, fake_storage
) -> None:
    product = await create_product(client, admin_headers, category.slug)
    response = await upload_image(client, customer_headers, product["id"])
    assert response.status_code == 403


async def test_upload_rejects_content_type_spoofing(
    client: AsyncClient, category, admin_headers: dict[str, str], fake_storage
) -> None:
    product = await create_product(client, admin_headers, category.slug)
    response = await client.post(
        f"/api/v1/products/{product['id']}/images",
        headers=admin_headers,
        files={"file": ("fake.jpg", PNG, "image/jpeg")},
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "image_type_mismatch"
    assert fake_storage.saved == []


async def test_images_of_delisted_product_are_admin_only(
    client: AsyncClient,
    session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    category = await make_category(session)
    product = await make_product(session, category, is_active=False)
    product_id = product.id

    public = await client.get(f"/api/v1/products/{product_id}/images")
    assert public.status_code == 404

    admin = await client.get(
        f"/api/v1/products/{product_id}/images",
        params={"include_inactive": "true"},
        headers=admin_headers,
    )
    assert admin.status_code == 200
    assert admin.json()["data"]["total"] == 0


# ---------------------------------------------------------------------------
#  Categories
# ---------------------------------------------------------------------------


async def test_category_featured_flag_and_image(
    client: AsyncClient, admin_headers: dict[str, str], fake_storage
) -> None:
    created = await client.post(
        "/api/v1/categories",
        json={
            "name": "Seasonal Specials",
            "is_featured": True,
            "display_order": 3,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    category = created.json()["data"]["category"]
    assert category["is_featured"] is True

    listing = await client.get("/api/v1/categories")
    row = next(item for item in listing.json()["data"]["categories"] if item["id"] == category["id"])
    assert row["is_featured"] is True

    uploaded = await client.post(
        f"/api/v1/categories/{category['id']}/image",
        headers=admin_headers,
        files={"file": ("seasonal.png", PNG, "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["data"]["category"]["image_url"].startswith("/media/")
    assert len(fake_storage.saved) == 1


async def test_category_image_requires_manage_permission(
    client: AsyncClient, category, customer_headers: dict[str, str], fake_storage
) -> None:
    response = await client.post(
        f"/api/v1/categories/{category.id}/image",
        headers=customer_headers,
        files={"file": ("cake.jpg", JPEG, "image/jpeg")},
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
#  Banners
# ---------------------------------------------------------------------------


async def test_banner_image_upload_replaces_url(
    client: AsyncClient,
    session: AsyncSession,
    admin_headers: dict[str, str],
    fake_storage: FakeStorage,
) -> None:
    banner = await make_banner(session)

    uploaded = await client.post(
        f"/api/v1/banners/{banner.id}/image",
        headers=admin_headers,
        files={"file": ("hero.png", PNG, "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["data"]["banner"]["image_url"].startswith("/media/banners/")
    assert len(fake_storage.saved) == 1


async def test_banner_image_upload_requires_manage_permission(
    client: AsyncClient,
    session: AsyncSession,
    customer_headers: dict[str, str],
    fake_storage: FakeStorage,
) -> None:
    banner = await make_banner(session)

    response = await client.post(
        f"/api/v1/banners/{banner.id}/image",
        headers=customer_headers,
        files={"file": ("hero.png", PNG, "image/png")},
    )
    assert response.status_code == 403
    assert fake_storage.saved == []


