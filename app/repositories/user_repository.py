"""User persistence."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.order import Order
from ..models.user import Role, User


@dataclass(frozen=True, slots=True)
class CustomerFilter:
    """Everything that narrows a customer listing."""

    q: str | None = None
    is_active: bool | None = None
    role: Role | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None


class UserRepository:
    """CRUD and lookups for :class:`~app.models.user.User`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, **values: object) -> User:
        user = User(**values)
        self.session.add(user)
        await self.session.flush()
        return user

    async def get_by_id(self, user_id: uuid.UUID | str) -> User | None:
        return await self.session.get(User, self._as_uuid(user_id))

    async def get_by_email(self, email: str) -> User | None:
        """Emails are normalised to lowercase on write, so compare lowercased."""
        result = await self.session.execute(
            select(User).where(func.lower(User.email) == email.strip().lower())
        )
        return result.scalar_one_or_none()

    async def email_exists(self, email: str) -> bool:
        result = await self.session.execute(
            select(func.count())
            .select_from(User)
            .where(func.lower(User.email) == email.strip().lower())
        )
        return bool(result.scalar_one())

    async def update(self, user: User, **values: object) -> User:
        for key, value in values.items():
            if value is not None or key in {"phone", "line2"}:
                setattr(user, key, value)
        await self.session.flush()
        return user

    async def set_role(self, user: User, role: Role) -> User:
        await self.session.execute(
            update(User).where(User.id == user.id).values(role=role)
        )
        user.role = role
        await self.session.flush()
        return user

    async def set_active(self, user: User, is_active: bool) -> User:
        user.is_active = is_active
        await self.session.flush()
        return user

    async def set_password_hash(self, user: User, password_hash: str) -> User:
        user.hashed_password = password_hash
        await self.session.flush()
        return user

    async def count(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(User))
        return int(result.scalar_one())

    async def list_customers(
        self,
        *,
        filters: CustomerFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[User], int]:
        """Return one page of customers plus the total number of matches."""
        filters = filters or CustomerFilter()
        conditions: list = []
        if filters.q:
            pattern = f"%{filters.q.strip()}%"
            conditions.append(
                or_(
                    User.full_name.ilike(pattern),
                    User.email.ilike(pattern),
                    User.phone.ilike(pattern),
                )
            )
        if filters.is_active is not None:
            conditions.append(User.is_active.is_(filters.is_active))
        if filters.role is not None:
            conditions.append(User.role == filters.role)
        if filters.created_from is not None:
            conditions.append(User.created_at >= filters.created_from)
        if filters.created_to is not None:
            conditions.append(User.created_at <= filters.created_to)

        total_result = await self.session.execute(
            select(func.count()).select_from(User).where(*conditions)
        )
        total = int(total_result.scalar_one())

        result = await self.session.execute(
            select(User)
            .where(*conditions)
            .order_by(User.created_at.desc(), User.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def customer_stats(self, user_id: uuid.UUID) -> dict[str, object]:
        """Lifetime order activity for one customer."""
        rows = await self.session.execute(
            select(
                func.count(Order.id),
                func.coalesce(func.sum(Order.total), 0),
                func.max(Order.created_at),
            ).where(Order.user_id == user_id)
        )
        count, total, last_order = rows.one()
        return {
            "total_orders": int(count),
            "lifetime_spending": Decimal(str(total)).quantize(Decimal("0.01")),
            "last_order_at": last_order,
        }

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
