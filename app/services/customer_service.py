"""Customer administration business logic.

Every projection is read-only and server-computed: the admin never receives a
password hash, refresh token, or verification token, and all money figures are
derived from stored order rows rather than trusted from any client.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, NotFoundError
from ..core.logging import get_logger
from ..models.address import Address
from ..models.order import Order
from ..models.user import User
from ..repositories.user_repository import CustomerFilter, UserRepository

logger = get_logger(__name__)


class CustomerService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)

    # -------------------------------------------------------------------- read
    async def list(
        self,
        *,
        filters: CustomerFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[User], int]:
        return await self.users.list_customers(
            filters=filters, limit=limit, offset=offset
        )

    async def get(self, user_id: uuid.UUID) -> User:
        user = await self.users.get_by_id(user_id)
        if user is None:
            raise NotFoundError("Customer not found", error_code="customer_not_found")
        return user

    async def set_active(
        self,
        user_id: uuid.UUID,
        is_active: bool,
        *,
        actor_id: uuid.UUID,
    ) -> User:
        """Enable or disable a customer account.

        An administrator may not disable their own account: that would lock the
        acting session out mid-request and is never the intent.
        """
        if user_id == actor_id and not is_active:
            raise ConflictError(
                "You cannot deactivate your own account",
                error_code="cannot_deactivate_self",
            )
        user = await self.get(user_id)
        if user.is_active == is_active:
            return user
        logger.info(
            "customer.status_changed",
            user_id=str(user.id),
            actor_id=str(actor_id),
            is_active=is_active,
        )
        return await self.users.set_active(user, is_active)

    async def stats(self, user_id: uuid.UUID) -> dict[str, object]:
        """Lifetime activity for a customer, raising 404 when absent."""
        await self.get(user_id)  # 404 if the customer does not exist
        return await self.users.customer_stats(user_id)

    async def addresses(self, user_id: uuid.UUID) -> list[Address]:
        """The customer's delivery addresses, default first then newest."""
        await self.get(user_id)  # 404 if the customer does not exist
        result = await self.session.execute(
            select(Address)
            .where(Address.user_id == user_id)
            .order_by(Address.is_default.desc(), Address.created_at.desc())
        )
        return list(result.scalars().all())

    async def orders(
        self,
        user_id: uuid.UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Order], int]:
        """One page of a customer's orders plus the total number of orders."""
        await self.get(user_id)  # 404 if the customer does not exist
        total_result = await self.session.execute(
            select(func.count()).select_from(Order).where(Order.user_id == user_id)
        )
        total = int(total_result.scalar_one())
        result = await self.session.execute(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total


__all__ = ["CustomerService"]
