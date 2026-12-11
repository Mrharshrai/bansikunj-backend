"""Product review tests.

These cover the rules that make reviews trustworthy: only a customer with a
delivered order may post, one review per customer per product, moderation gates
public visibility, and the product rating aggregates only reflect approved
reviews. They also cover ownership, pagination, filtering, and the admin queue.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import OrderStatus
from tests.conftest import (
    _make_user,
    auth_header_for,
    make_category,
    make_product,
    make_purchase_order,
    make_review,
)

pytestmark = pytest.mark.asyncio

PRODUCTS = "/api/v1/products"
REVIEWS_ADMIN = "/api/v1/reviews/admin"
MY_REVIEWS = "/api/v1/users/me/reviews"


def data(response) -> dict:
    return response.json()["data"]


async def seed_product(session: AsyncSession, **kwargs):
    category = await make_category(session, slug=f"reviews-{uuid.uuid4().hex[:8]}")
    return await make_product(session, category, **kwargs)


def review_url(product) -> str:
    return f"{PRODUCTS}/{product.slug}/reviews"


async def submit(client: AsyncClient, headers: dict, product, **overrides):
    body = {
        "rating": 5,
        "title": "Lovely cookies",
        "content": "Crisp edges, soft centre. Would order again.",
    }
    body.update(overrides)
    return await client.post(review_url(product), json=body, headers=headers)


async def approve(client: AsyncClient, headers: dict, review_id: str):
    response = await client.patch(
        f"{REVIEWS_ADMIN}/{review_id}/approve", headers=headers
    )
    assert response.status_code == 200, response.text
    return data(response)


async def product_rating(client: AsyncClient, product) -> tuple:
    response = await client.get(f"{PRODUCTS}/{product.slug}")
    assert response.status_code == 200, response.text
    product_data = data(response)["product"]
    return product_data["rating"], product_data["review_count"]


class TestPublicListing:
    async def test_empty_product_has_a_zero_summary(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        response = await client.get(review_url(product))
        assert response.status_code == 200, response.text
        page = data(response)
        assert page["reviews"] == []
        assert page["total"] == 0
        assert page["summary"] == {
            "average": None,
            "count": 0,
            "distribution": [
                {"rating": 5, "count": 0},
                {"rating": 4, "count": 0},
                {"rating": 3, "count": 0},
                {"rating": 2, "count": 0},
                {"rating": 1, "count": 0},
            ],
        }
        assert page["can_review"] is False
        assert page["my_review"] is None

    async def test_only_approved_reviews_are_public(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        approved_user = await _make_user(session, full_name="Approved Reviewer")
        pending_user = await _make_user(session, full_name="Pending Reviewer")
        await make_review(
            session,
            product,
            approved_user,
            title="Great",
            content="Approved text",
            is_approved=True,
        )
        await make_review(
            session,
            product,
            pending_user,
            title="Private",
            content="Pending text",
            is_approved=False,
        )

        page = data(await client.get(review_url(product)))
        assert page["total"] == 1
        assert [review["title"] for review in page["reviews"]] == ["Great"]
        assert page["reviews"][0]["reviewer_name"] == "Approved Reviewer"
        assert page["summary"]["count"] == 1
        assert page["summary"]["average"] == 5.0

    async def test_rating_filter_narrows_rows_but_not_summary(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        for rating in (5, 5, 3):
            user = await _make_user(session)
            await make_review(
                session,
                product,
                user,
                rating=rating,
                content=f"{rating} star review",
                is_approved=True,
            )

        page = data(
            await client.get(review_url(product), params={"rating": 5})
        )
        assert page["total"] == 2
        assert all(review["rating"] == 5 for review in page["reviews"])
        # The summary describes the whole product, not the filtered page.
        assert page["summary"]["count"] == 3
        assert page["summary"]["average"] == pytest.approx(4.3)

    async def test_pagination_reports_pages(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        for _ in range(3):
            user = await _make_user(session)
            await make_review(session, product, user, is_approved=True)

        page = data(
            await client.get(review_url(product), params={"page": 2, "limit": 2})
        )
        assert page["total"] == 3
        assert page["page"] == 2
        assert page["limit"] == 2
        assert page["pages"] == 2
        assert len(page["reviews"]) == 1

    async def test_unknown_or_inactive_product_is_404(
        self, client: AsyncClient, session: AsyncSession
    ):
        missing = await client.get(f"{PRODUCTS}/no-such-product/reviews")
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "product_not_found"

        inactive = await seed_product(session, is_active=False)
        response = await client.get(review_url(inactive))
        assert response.status_code == 404


class TestCreate:
    async def test_requires_authentication(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        response = await client.post(
            review_url(product),
            json={"rating": 5, "content": "Nice"},
        )
        assert response.status_code == 401

    async def test_verified_buyer_can_submit_for_moderation(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        order = await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)

        response = await submit(client, headers, product)
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["message"] == "Review submitted for moderation"
        review = body["data"]
        assert review["rating"] == 5
        assert review["title"] == "Lovely cookies"
        assert review["is_approved"] is False
        assert review["is_verified_purchase"] is True
        assert review["reviewer_name"] == customer.full_name

        # It is not public and does not count until approved.
        page = data(await client.get(review_url(product)))
        assert page["total"] == 0
        assert await product_rating(client, product) == (None, 0)

        admin_page = data(
            await client.get(
                REVIEWS_ADMIN, headers=admin_headers, params={"is_approved": False}
            )
        )
        assert admin_page["total"] == 1
        assert admin_page["reviews"][0]["id"] == review["id"]
        assert admin_page["reviews"][0]["order_id"] == str(order.id)

    async def test_purchase_must_be_delivered(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        for status in (
            OrderStatus.PENDING,
            OrderStatus.CONFIRMED,
            OrderStatus.SHIPPED,
            OrderStatus.CANCELLED,
        ):
            await make_purchase_order(session, customer, product, status=status)

        headers = await auth_header_for(client, customer)
        response = await submit(client, headers, product)
        assert response.status_code == 403
        assert response.json()["error_code"] == "purchase_required"

    async def test_customer_without_a_purchase_is_forbidden(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        user = await _make_user(session)
        headers = await auth_header_for(client, user)
        response = await submit(client, headers, product)
        assert response.status_code == 403
        assert response.json()["error_code"] == "purchase_required"

    async def test_purchase_of_a_different_product_does_not_count(
        self, client: AsyncClient, session: AsyncSession
    ):
        purchased = await seed_product(session)
        other = await seed_product(session)
        user = await _make_user(session)
        await make_purchase_order(session, user, purchased)

        headers = await auth_header_for(client, user)
        response = await submit(client, headers, other)
        assert response.status_code == 403

    async def test_one_review_per_customer_per_product(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)

        first = await submit(client, headers, product)
        assert first.status_code == 201, first.text
        second = await submit(client, headers, product)
        assert second.status_code == 409
        assert second.json()["error_code"] == "review_already_exists"

    @pytest.mark.parametrize("rating", [0, 6, -1])
    async def test_rating_must_be_one_to_five(
        self, client: AsyncClient, session: AsyncSession, customer, rating
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        response = await submit(client, headers, product, rating=rating)
        assert response.status_code == 422

    async def test_blank_content_is_rejected(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        response = await submit(client, headers, product, content="   ")
        assert response.status_code == 422

    async def test_blank_title_is_stored_as_none(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        response = await submit(client, headers, product, title="   ")
        assert response.status_code == 201, response.text
        assert response.json()["data"]["title"] is None


class TestModeration:
    async def test_admin_listing_requires_permission(
        self, client: AsyncClient, customer_headers
    ):
        response = await client.get(REVIEWS_ADMIN, headers=customer_headers)
        assert response.status_code == 403

    async def test_admin_listing_filters_and_searches(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await seed_product(session)
        first = await _make_user(session, full_name="Meera Rao")
        second = await _make_user(session, full_name="Kabir Shah")
        await make_review(
            session,
            product,
            first,
            title="Crisp",
            content="The best biscuits",
            rating=5,
            is_approved=True,
        )
        await make_review(
            session,
            product,
            second,
            title="Average",
            content="A little dry",
            rating=3,
            is_approved=False,
        )

        all_rows = data(await client.get(REVIEWS_ADMIN, headers=admin_headers))
        assert all_rows["total"] == 2

        pending = data(
            await client.get(
                REVIEWS_ADMIN,
                headers=admin_headers,
                params={"is_approved": False},
            )
        )
        assert pending["total"] == 1
        assert pending["reviews"][0]["reviewer_email"] == second.email

        by_content = data(
            await client.get(
                REVIEWS_ADMIN, headers=admin_headers, params={"q": "biscuits"}
            )
        )
        assert by_content["total"] == 1
        assert by_content["reviews"][0]["title"] == "Crisp"

        by_reviewer = data(
            await client.get(
                REVIEWS_ADMIN, headers=admin_headers, params={"q": "Kabir"}
            )
        )
        assert by_reviewer["total"] == 1

        by_rating = data(
            await client.get(
                REVIEWS_ADMIN, headers=admin_headers, params={"rating": 3}
            )
        )
        assert by_rating["total"] == 1

        by_product = data(
            await client.get(
                REVIEWS_ADMIN,
                headers=admin_headers,
                params={"product_id": str(product.id)},
            )
        )
        assert by_product["total"] == 2

    async def test_approval_publishes_review_and_updates_aggregates(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product, rating=4))

        approved = await approve(client, admin_headers, created["id"])
        assert approved["is_approved"] is True
        assert approved["moderated_by_id"] is not None
        assert approved["moderated_at"] is not None

        assert await product_rating(client, product) == ("4.0", 1)

        page = data(await client.get(review_url(product)))
        assert page["total"] == 1
        assert page["summary"]["average"] == 4.0
        assert page["summary"]["distribution"][1] == {"rating": 4, "count": 1}

    async def test_multiple_approved_reviews_average_and_round(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await seed_product(session)
        review_ids = []
        for rating in (5, 5, 4):
            user = await _make_user(session)
            review = await make_review(
                session, product, user, rating=rating, is_approved=False
            )
            review_ids.append(str(review.id))

        for review_id in review_ids:
            await approve(client, admin_headers, review_id)

        # 14 / 3 = 4.666... -> 4.7 at one decimal place.
        assert await product_rating(client, product) == ("4.7", 3)

        page = data(await client.get(review_url(product)))
        assert page["summary"]["average"] == 4.7
        assert page["summary"]["distribution"] == [
            {"rating": 5, "count": 2},
            {"rating": 4, "count": 1},
            {"rating": 3, "count": 0},
            {"rating": 2, "count": 0},
            {"rating": 1, "count": 0},
        ]

    async def test_unapproval_hides_review_and_reverts_aggregates(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product))
        await approve(client, admin_headers, created["id"])
        assert await product_rating(client, product) == ("5.0", 1)

        response = await client.patch(
            f"{REVIEWS_ADMIN}/{created['id']}/unapprove",
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        assert data(response)["is_approved"] is False

        assert await product_rating(client, product) == (None, 0)
        page = data(await client.get(review_url(product)))
        assert page["total"] == 0

    async def test_admin_can_get_and_delete_a_review(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        product = await seed_product(session)
        user = await _make_user(session)
        review = await make_review(session, product, user, is_approved=True)

        fetched = await client.get(
            f"{REVIEWS_ADMIN}/{review.id}", headers=admin_headers
        )
        assert fetched.status_code == 200, fetched.text
        assert data(fetched)["id"] == str(review.id)

        deleted = await client.delete(
            f"{REVIEWS_ADMIN}/{review.id}", headers=admin_headers
        )
        assert deleted.status_code == 200, deleted.text

        missing = await client.get(
            f"{REVIEWS_ADMIN}/{review.id}", headers=admin_headers
        )
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "review_not_found"

    async def test_deleting_an_approved_review_reverts_aggregates(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product, rating=3))
        await approve(client, admin_headers, created["id"])
        assert await product_rating(client, product) == ("3.0", 1)

        await client.delete(
            f"{REVIEWS_ADMIN}/{created['id']}", headers=admin_headers
        )
        assert await product_rating(client, product) == (None, 0)


class TestOwnReviews:
    async def test_requires_authentication(self, client: AsyncClient):
        response = await client.get(MY_REVIEWS)
        assert response.status_code == 401

    async def test_list_includes_pending_reviews_with_product_details(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        await submit(client, headers, product)

        page = data(await client.get(MY_REVIEWS, headers=headers))
        assert page["total"] == 1
        review = page["reviews"][0]
        assert review["is_approved"] is False
        assert review["product_name"] == product.name
        assert review["product_slug"] == product.slug

    async def test_public_listing_shows_my_pending_review_to_me_only(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product))

        mine = data(await client.get(review_url(product), headers=headers))
        assert mine["my_review"]["id"] == created["id"]
        assert mine["can_review"] is False
        assert mine["total"] == 0

        anonymous = data(await client.get(review_url(product)))
        assert anonymous["my_review"] is None

    async def test_eligible_buyer_receives_can_review(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)

        page = data(await client.get(review_url(product), headers=headers))
        assert page["can_review"] is True
        assert page["my_review"] is None

    async def test_editing_returns_review_to_moderation(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product, rating=5))
        await approve(client, admin_headers, created["id"])
        assert await product_rating(client, product) == ("5.0", 1)

        response = await client.patch(
            f"/api/v1/reviews/{created['id']}",
            json={"rating": 2, "content": "On reflection, too sweet."},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        updated = data(response)
        assert updated["rating"] == 2
        assert updated["content"] == "On reflection, too sweet."
        assert updated["is_approved"] is False

        assert await product_rating(client, product) == (None, 0)

    async def test_cannot_edit_someone_elses_review(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        owner = await _make_user(session)
        other = await _make_user(session)
        review = await make_review(session, product, owner)

        headers = await auth_header_for(client, other)
        response = await client.patch(
            f"/api/v1/reviews/{review.id}",
            json={"rating": 1},
            headers=headers,
        )
        assert response.status_code == 403
        assert response.json()["error_code"] == "review_not_owned"

    async def test_edit_requires_at_least_one_field(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product))

        response = await client.patch(
            f"/api/v1/reviews/{created['id']}", json={}, headers=headers
        )
        assert response.status_code == 422

    async def test_optionally_clears_the_title(
        self, client: AsyncClient, session: AsyncSession, customer
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product))
        assert created["title"] == "Lovely cookies"

        response = await client.patch(
            f"/api/v1/reviews/{created['id']}",
            json={"title": None},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert data(response)["title"] is None

    async def test_cannot_delete_someone_elses_review(
        self, client: AsyncClient, session: AsyncSession
    ):
        product = await seed_product(session)
        owner = await _make_user(session)
        other = await _make_user(session)
        review = await make_review(session, product, owner)

        headers = await auth_header_for(client, other)
        response = await client.delete(
            f"/api/v1/reviews/{review.id}", headers=headers
        )
        assert response.status_code == 403

    async def test_owner_can_delete_and_aggregates_revert(
        self,
        client: AsyncClient,
        session: AsyncSession,
        customer,
        admin_headers,
    ):
        product = await seed_product(session)
        await make_purchase_order(session, customer, product)
        headers = await auth_header_for(client, customer)
        created = data(await submit(client, headers, product))
        await approve(client, admin_headers, created["id"])
        assert await product_rating(client, product) == ("5.0", 1)

        response = await client.delete(
            f"/api/v1/reviews/{created['id']}", headers=headers
        )
        assert response.status_code == 200, response.text

        page = data(await client.get(MY_REVIEWS, headers=headers))
        assert page["total"] == 0
        assert await product_rating(client, product) == (None, 0)


class TestProductAggregates:
    async def test_rating_sort_uses_moderated_reviews(
        self, client: AsyncClient, session: AsyncSession, admin_headers
    ):
        excellent = await seed_product(session, name="Excellent")
        average = await seed_product(session, name="Average")

        for product, ratings in ((excellent, (5, 5)), (average, (3,))):
            for rating in ratings:
                user = await _make_user(session)
                review = await make_review(
                    session, product, user, rating=rating
                )
                await approve(client, admin_headers, str(review.id))

        response = await client.get(
            f"{PRODUCTS}", params={"sort": "rating"}
        )
        assert response.status_code == 200, response.text
        products = data(response)["products"]
        assert products[0]["name"] == "Excellent"
        assert products[-1]["name"] == "Average"
