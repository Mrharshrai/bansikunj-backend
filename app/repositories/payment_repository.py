"""Payment persistence.

Lookups are deliberately narrow: a payment is always found either by the order
it belongs to, or by the provider order id that a webhook/verification quotes.
The latter is locked with ``FOR UPDATE`` before it is changed, so two deliveries
of the same webhook cannot both observe ``created`` and both write ``paid``.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, or_, select, String
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.payment import Payment, PaymentRefund, PaymentStatus


@dataclass(frozen=True, slots=True)
class PaymentFilter:
    """Everything that narrows a payment listing."""

    q: str | None = None
    status: PaymentStatus | None = None
    method: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, payment: Payment) -> Payment:
        self.session.add(payment)
        await self.session.flush()
        return payment

    async def get_by_id(
        self, payment_id: uuid.UUID | str, *, for_update: bool = False
    ) -> Payment | None:
        statement = select(Payment).where(Payment.id == self._as_uuid(payment_id))
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_order_id(
        self, order_id: uuid.UUID | str, *, for_update: bool = False
    ) -> Payment | None:
        statement = select(Payment).where(
            Payment.order_id == self._as_uuid(order_id)
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_provider_order_id(
        self, provider_order_id: str, *, for_update: bool = False
    ) -> Payment | None:
        statement = select(Payment).where(
            Payment.provider_order_id == provider_order_id
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_provider_payment_id(
        self, provider_payment_id: str, *, for_update: bool = False
    ) -> Payment | None:
        statement = select(Payment).where(
            Payment.provider_payment_id == provider_payment_id
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def save(self, payment: Payment) -> Payment:
        await self.session.flush()
        return payment

    # -------------------------------------------------------------- refunds
    async def create_refund(self, refund: PaymentRefund) -> PaymentRefund:
        self.session.add(refund)
        await self.session.flush()
        return refund

    async def list_refunds(self, payment_id: uuid.UUID | str) -> list[PaymentRefund]:
        result = await self.session.execute(
            select(PaymentRefund)
            .where(PaymentRefund.payment_id == self._as_uuid(payment_id))
            .order_by(
                PaymentRefund.created_at.desc(), PaymentRefund.id.desc()
            )
        )
        return list(result.scalars().all())

    async def get_refund_by_provider_id(
        self, provider_refund_id: str, *, for_update: bool = False
    ) -> PaymentRefund | None:
        statement = select(PaymentRefund).where(
            PaymentRefund.provider_refund_id == provider_refund_id
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_refund_by_idempotency(
        self, payment_id: uuid.UUID | str, idempotency_key: str
    ) -> PaymentRefund | None:
        result = await self.session.execute(
            select(PaymentRefund).where(
                PaymentRefund.payment_id == self._as_uuid(payment_id),
                PaymentRefund.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()

    async def list_payments(
        self,
        *,
        filters: PaymentFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Payment], int]:
        """Return one page of payments plus the total number of matches."""
        filters = filters or PaymentFilter()
        conditions: list = []
        if filters.q:
            pattern = f"%{filters.q.strip()}%"
            conditions.append(
                or_(
                    Payment.provider_order_id.ilike(pattern),
                    Payment.provider_payment_id.ilike(pattern),
                    Payment.provider_refund_id.ilike(pattern),
                    Payment.id.cast(String).ilike(pattern),
                    Payment.order_id.cast(String).ilike(pattern),
                )
            )
        if filters.status is not None:
            conditions.append(Payment.status == filters.status)
        if filters.method:
            conditions.append(
                func.lower(Payment.method) == filters.method.strip().lower()
            )
        if filters.date_from is not None:
            conditions.append(Payment.created_at >= filters.date_from)
        if filters.date_to is not None:
            conditions.append(Payment.created_at <= filters.date_to)

        total_result = await self.session.execute(
            select(func.count()).select_from(Payment).where(*conditions)
        )
        total = int(total_result.scalar_one())

        result = await self.session.execute(
            select(Payment)
            .where(*conditions)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


__all__ = ["PaymentRepository"]
