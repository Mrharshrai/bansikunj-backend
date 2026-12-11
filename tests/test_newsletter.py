"""Newsletter subscription tests.

Subscriptions are owned by an email address, not by a user account. Duplicates
by email are impossible because ``email`` is unique and re-subscribing
re-activates the existing row instead of creating a second one.
"""
from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from app.models.newsletter import NewsletterSource
from tests.conftest import admin_headers, auth_header_for, make_newsletter_subscription

pytestmark = pytest.mark.asyncio

NEWSLETTER = "/api/v1/newsletter"


def data(response) -> dict:
    return response.json()["data"]


class TestPublicSubscribe:
    async def test_subscribe_new_email(
        self, client: AsyncClient
    ):
        response = await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "new@example.com", "name": "New Subscriber"},
        )
        assert response.status_code == 201, response.text
        body = data(response)
        assert body["email"] == "new@example.com"
        assert body["is_subscribed"] is True
        assert body["source"] == "website"

    async def test_subscribe_normalises_email_to_lowercase(
        self, client: AsyncClient
    ):
        response = await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "NEW@Example.COM"},
        )
        assert response.status_code == 201, response.text
        body = data(response)
        assert body["email"] == "new@example.com"

    async def test_subscribe_rejects_invalid_email(
        self, client: AsyncClient
    ):
        response = await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "not-an-email"},
        )
        assert response.status_code == 422, response.text

    async def test_resubscribing_unsubscribed_email_reactivates(
        self, client: AsyncClient, session
    ):
        await make_newsletter_subscription(
            session,
            email="react@example.com",
            is_subscribed=False,
        )
        response = await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "react@example.com"},
        )
        assert response.status_code == 201, response.text
        body = data(response)
        assert body["is_subscribed"] is True

    async def test_subscribing_same_email_twice_is_not_a_duplicate(
        self, client: AsyncClient
    ):
        await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "dup@example.com"},
        )
        response = await client.post(
            f"{NEWSLETTER}/subscribe",
            json={"email": "dup@example.com"},
        )
        assert response.status_code == 201, response.text
        body = data(response)
        assert body["is_subscribed"] is True

    async def test_unsubscribe_an_active_subscription(
        self, client: AsyncClient, session
    ):
        await make_newsletter_subscription(
            session, email="bye@example.com", is_subscribed=True
        )
        response = await client.post(
            f"{NEWSLETTER}/unsubscribe",
            json={"email": "bye@example.com"},
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["email"] == "bye@example.com"
        assert body["is_subscribed"] is False

    async def test_unsubscribe_a_non_subscribed_email_is_a_404(
        self, client: AsyncClient
    ):
        response = await client.post(
            f"{NEWSLETTER}/unsubscribe",
            json={"email": "never@example.com"},
        )
        assert response.status_code == 404, response.text
        assert response.json()["error_code"] == "newsletter_subscription_not_found"


class TestAdminListing:
    async def test_listing_requires_admin(self, client: AsyncClient):
        response = await client.get(f"{NEWSLETTER}/admin")
        assert response.status_code == 401

    async def test_listing_returns_all_subscriptions(
        self, client: AsyncClient, session, admin_headers
    ):
        await make_newsletter_subscription(
            session, email="one@example.com", is_subscribed=True
        )
        await make_newsletter_subscription(
            session, email="two@example.com", is_subscribed=False
        )

        response = await client.get(f"{NEWSLETTER}/admin", headers=admin_headers)
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["total"] >= 2
        emails = {s["email"] for s in body["subscriptions"]}
        assert "one@example.com" in emails
        assert "two@example.com" in emails

    async def test_listing_filters_by_subscription_status(
        self, client: AsyncClient, session, admin_headers
    ):
        await make_newsletter_subscription(
            session, email="active@example.com", is_subscribed=True
        )
        await make_newsletter_subscription(
            session, email="inactive@example.com", is_subscribed=False
        )

        active = await client.get(
            f"{NEWSLETTER}/admin?is_subscribed=true", headers=admin_headers
        )
        assert active.status_code == 200
        active_body = data(active)
        assert all(s["is_subscribed"] for s in active_body["subscriptions"])

        inactive = await client.get(
            f"{NEWSLETTER}/admin?is_subscribed=false", headers=admin_headers
        )
        assert inactive.status_code == 200
        inactive_body = data(inactive)
        assert all(not s["is_subscribed"] for s in inactive_body["subscriptions"])

    async def test_listing_is_paginated(
        self, client: AsyncClient, session, admin_headers
    ):
        for i in range(5):
            await make_newsletter_subscription(
                session, email=f"user{i}@example.com"
            )

        first = data(
            await client.get(f"{NEWSLETTER}/admin?page=1&limit=2", headers=admin_headers)
        )
        assert len(first["subscriptions"]) == 2
        assert first["total"] >= 5
        assert first["pages"] >= 3

    async def test_listing_searches_email_and_name(
        self, client: AsyncClient, session, admin_headers
    ):
        await make_newsletter_subscription(
            session, email="findme@example.com", name="Find Me Person"
        )
        await make_newsletter_subscription(
            session, email="other@example.com", name="Other Person"
        )

        by_email = data(
            await client.get(f"{NEWSLETTER}/admin?q=findme", headers=admin_headers)
        )
        assert by_email["total"] >= 1
        assert by_email["subscriptions"][0]["email"] == "findme@example.com"

        by_name = data(
            await client.get(f"{NEWSLETTER}/admin?q=Find%20Me", headers=admin_headers)
        )
        assert by_name["total"] >= 1
        assert by_name["subscriptions"][0]["name"] == "Find Me Person"

    async def test_get_one_subscription(
        self, client: AsyncClient, session, newsletter_subscription, admin_headers
    ):
        response = await client.get(
            f"{NEWSLETTER}/admin/{newsletter_subscription.id}", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["id"] == str(newsletter_subscription.id)
        assert body["email"] == newsletter_subscription.email

    async def test_get_unknown_subscription_is_a_404(
        self, client: AsyncClient, session, admin_headers
    ):
        response = await client.get(
            f"{NEWSLETTER}/admin/{uuid.uuid4()}", headers=admin_headers
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "newsletter_subscription_not_found"

    async def test_update_subscription(
        self, client: AsyncClient, session, newsletter_subscription, admin_headers
    ):
        response = await client.patch(
            f"{NEWSLETTER}/admin/{newsletter_subscription.id}",
            json={"name": "Updated Name", "is_subscribed": False},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        body = data(response)
        assert body["name"] == "Updated Name"
        assert body["is_subscribed"] is False

    async def test_delete_subscription(
        self, client: AsyncClient, session, admin_headers
    ):
        sub = await make_newsletter_subscription(
            session, email="todelete@example.com"
        )
        response = await client.delete(
            f"{NEWSLETTER}/admin/{sub.id}", headers=admin_headers
        )
        assert response.status_code == 200, response.text

        # Deleted subscription can no longer be fetched.
        response = await client.get(
            f"{NEWSLETTER}/admin/{sub.id}", headers=admin_headers
        )
        assert response.status_code == 404


__all__ = []
