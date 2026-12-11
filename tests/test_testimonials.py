"""Testimonial tests.

Testimonials are moderated: public routes return only approved testimonials,
featured ones first. Admin routes create, update, approve/unapprove,
feature/unfeature and delete testimonials.
"""
from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from app.models.testimonial import Testimonial
from tests.conftest import admin_headers, auth_header_for, make_testimonial

pytestmark = pytest.mark.asyncio

TESTIMONIALS = "/api/v1/testimonials"


def data(response) -> dict:
    return response.json()["data"]


class TestPublicListing:
    async def test_listing_returns_only_approved_testimonials(
        self, client: AsyncClient, session
    ):
        await make_testimonial(
            session,
            name="Approved Customer",
            is_approved=True,
            is_featured=True,
            display_order=0,
        )
        await make_testimonial(
            session,
            name="Unapproved Customer",
            is_approved=False,
            display_order=1,
        )

        response = await client.get(TESTIMONIALS)
        assert response.status_code == 200, response.text
        body = data(response)
        names = [t["name"] for t in body["testimonials"]]
        assert "Approved Customer" in names
        assert "Unapproved Customer" not in names

    async def test_featured_testimonials_come_first(
        self, client: AsyncClient, session
    ):
        await make_testimonial(
            session, name="Featured", is_approved=True, is_featured=True,
            display_order=0,
        )
        await make_testimonial(
            session, name="Regular", is_approved=True, is_featured=False,
            display_order=1,
        )

        body = data(await client.get(TESTIMONIALS))
        names = [t["name"] for t in body["testimonials"]]
        assert names.index("Featured") < names.index("Regular")

    async def test_unapproved_testimonial_is_not_publicly_visible(
        self, client: AsyncClient, session
    ):
        testimonial = await make_testimonial(
            session, name="Hidden", is_approved=False
        )
        response = await client.get(f"{TESTIMONIALS}/{testimonial.id}")
        assert response.status_code == 404

    async def test_get_one_approved_testimonial(
        self, client: AsyncClient, session, testimonial
    ):
        response = await client.get(f"{TESTIMONIALS}/{testimonial.id}")
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["id"] == str(testimonial.id)
        assert body["name"] == testimonial.name


class TestAdminCrud:
    async def test_listing_requires_admin(self, client: AsyncClient):
        response = await client.get(f"{TESTIMONIALS}/admin")
        assert response.status_code == 401

    async def test_create_testimonial(
        self, client: AsyncClient, session, admin_headers
    ):
        response = await client.post(
            f"{TESTIMONIALS}/admin",
            json={
                "name": "New Customer",
                "role": "Foodie",
                "content": "Best cookies in town!",
                "rating": 5,
                "is_approved": True,
                "is_featured": False,
            },
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        body = data(response)
        assert body["name"] == "New Customer"
        assert body["rating"] == 5
        assert body["is_approved"] is True

    async def test_create_rejects_invalid_rating(
        self, client: AsyncClient, session, admin_headers
    ):
        response = await client.post(
            f"{TESTIMONIALS}/admin",
            json={
                "name": "New Customer",
                "content": "Great!",
                "rating": 0,
            },
            headers=admin_headers,
        )
        assert response.status_code == 422, response.text

    async def test_get_one_testimonial_admin(
        self, client: AsyncClient, session, testimonial, admin_headers
    ):
        response = await client.get(
            f"{TESTIMONIALS}/admin/{testimonial.id}", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["id"] == str(testimonial.id)

    async def test_update_testimonial(
        self, client: AsyncClient, session, testimonial, admin_headers
    ):
        response = await client.patch(
            f"{TESTIMONIALS}/admin/{testimonial.id}",
            json={"role": "VIP", "rating": 4},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["role"] == "VIP"
        assert body["rating"] == 4

    async def test_approve_and_unapprove(
        self, client: AsyncClient, session, admin_headers
    ):
        t = await make_testimonial(session, name="Pending", is_approved=False)

        approved = await client.patch(
            f"{TESTIMONIALS}/admin/{t.id}/approve", headers=admin_headers
        )
        assert approved.status_code == 200, approved.text
        assert data(approved)["is_approved"] is True

        unapproved = await client.patch(
            f"{TESTIMONIALS}/admin/{t.id}/unapprove", headers=admin_headers
        )
        assert unapproved.status_code == 200, unapproved.text
        assert data(unapproved)["is_approved"] is False

    async def test_feature_and_unfeature(
        self, client: AsyncClient, session, admin_headers
    ):
        t = await make_testimonial(
            session, name="To Feature", is_approved=True, is_featured=False
        )

        featured = await client.patch(
            f"{TESTIMONIALS}/admin/{t.id}/feature", headers=admin_headers
        )
        assert featured.status_code == 200, featured.text
        assert data(featured)["is_featured"] is True

        unfeatured = await client.patch(
            f"{TESTIMONIALS}/admin/{t.id}/unfeature", headers=admin_headers
        )
        assert unfeatured.status_code == 200, unfeatured.text
        assert data(unfeatured)["is_featured"] is False

    async def test_feature_requires_approved_testimonial(
        self, client: AsyncClient, session, admin_headers
    ):
        t = await make_testimonial(
            session, name="Not Approved", is_approved=False
        )
        response = await client.patch(
            f"{TESTIMONIALS}/admin/{t.id}/feature", headers=admin_headers
        )
        assert response.status_code == 409, response.text
        assert response.json()["error_code"] == "testimonial_not_approved"

    async def test_delete_testimonial(
        self, client: AsyncClient, session, admin_headers
    ):
        t = await make_testimonial(session, name="To Delete")
        response = await client.delete(
            f"{TESTIMONIALS}/admin/{t.id}", headers=admin_headers
        )
        assert response.status_code == 200, response.text

        response = await client.get(
            f"{TESTIMONIALS}/admin/{t.id}", headers=admin_headers
        )
        assert response.status_code == 404


__all__ = []
