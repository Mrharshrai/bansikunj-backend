"""Razorpay payment flows.

The security-critical operations live here so there is one implementation of
each rule:

* **Signature verification** is HMAC-SHA256 over ``"<razorpay_order_id>|
  <razorpay_payment_id>"`` with the API key secret, compared in constant time.
  A checkout callback is just a browser claim until this passes.
* **Webhook verification** is HMAC-SHA256 over the *raw request body* with the
  webhook secret. Parsing and re-serialising before hashing would break the
  signature, so the endpoint hands this service the bytes it received.
* **Idempotency** comes from the payment row's unique provider identifiers and
  a row lock. Razorpay retries webhooks; a second ``payment.captured`` must not
  write a second payment, and must not confirm the order twice.

Payment capture confirms a pending order. A paid order is no longer cancellable
by the customer through the ordinary path; :meth:`refund` refunds first, then
cancels and releases stock, so the money and the inventory move together.
"""
from __future__ import annotations

from decimal import Decimal
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import Settings, get_settings
from ..core.exceptions import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from ..core.logging import get_logger
from ..models.order import CANCELLABLE_STATUSES, Order, OrderStatus, PaymentMethod
from ..models.payment import Payment, PaymentRefund, PaymentStatus, RefundStatus
from ..repositories.order_repository import OrderRepository
from ..repositories.payment_repository import PaymentRepository
from ..schemas.payment import PaymentVerifyIn, WebhookAck, to_paise
from .order_service import OrderService
from .razorpay_client import PaymentGateway, RazorpayClient

logger = get_logger(__name__)

PAID_EVENTS = frozenset({"payment.captured", "order.paid"})
FAILED_EVENTS = frozenset({"payment.failed"})
REFUND_EVENTS = frozenset({"refund.created", "refund.processed", "refund.failed"})


def compute_checkout_signature(
    razorpay_order_id: str, razorpay_payment_id: str, key_secret: str
) -> str:
    """The signature Razorpay checkout returns alongside a successful payment."""
    message = f"{razorpay_order_id}|{razorpay_payment_id}".encode()
    return hmac.new(key_secret.encode(), message, hashlib.sha256).hexdigest()


def verify_checkout_signature(
    razorpay_order_id: str,
    razorpay_payment_id: str,
    signature: str,
    key_secret: str,
) -> bool:
    expected = compute_checkout_signature(
        razorpay_order_id, razorpay_payment_id, key_secret
    )
    return hmac.compare_digest(expected, signature)


def compute_webhook_signature(raw_body: bytes, webhook_secret: str) -> str:
    return hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    raw_body: bytes, signature: str, webhook_secret: str
) -> bool:
    expected = compute_webhook_signature(raw_body, webhook_secret)
    return hmac.compare_digest(expected, signature)


class PaymentService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
        gateway: PaymentGateway | None = None,
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self.gateway = gateway or RazorpayClient(self.settings)
        self.payments = PaymentRepository(session)
        self.order_repository = OrderRepository(session)
        self.order_service = OrderService(session, self.settings)

    # ------------------------------------------------------------------ read
    async def get_for_user(self, user_id: uuid.UUID, order_id: uuid.UUID) -> Payment:
        """The payment for one of the caller's own orders, if one exists."""
        order = await self.order_service.get(user_id, order_id)
        payment = await self.payments.get_by_order_id(order.id)
        if payment is None:
            raise NotFoundError(
                "No payment exists for this order", error_code="payment_not_found"
            )
        return payment

    async def admin_detail(
        self, payment_id: uuid.UUID
    ) -> tuple[Payment, Order | None, list[PaymentRefund]]:
        """One payment with its order and the durable refund history."""
        payment = await self.payments.get_by_id(payment_id)
        if payment is None:
            raise NotFoundError(
                "Payment not found", error_code="payment_not_found"
            )
        order = await self.order_repository.get_any_by_id(payment.order_id)
        refunds = await self.payments.list_refunds(payment.id)
        return payment, order, refunds

    # ---------------------------------------------------------------- create
    async def create_for_order(self, user_id: uuid.UUID, order_id: uuid.UUID) -> Payment:
        """Create (or reuse) a Razorpay order for an online order.

        The order row is locked first, so two simultaneous "pay" clicks cannot
        both create a provider order and race the unique constraint.
        """
        order = await self.order_service.get(user_id, order_id)
        await self._lock_order(order.id)

        if order.payment_method is not PaymentMethod.ONLINE:
            raise ConflictError(
                "This order does not require an online payment",
                error_code="payment_not_required",
            )
        if order.status is not OrderStatus.PENDING:
            raise ConflictError(
                f"An order that is {order.status.value} cannot be paid for",
                error_code="order_not_payable",
                details={"status": order.status.value},
            )
        if order.payment_status is PaymentStatus.PAID:
            raise ConflictError(
                "This order has already been paid", error_code="order_already_paid"
            )
        if order.payment_status is PaymentStatus.REFUNDED:
            raise ConflictError(
                "This order has been refunded", error_code="order_already_refunded"
            )

        existing = await self.payments.get_by_order_id(order.id)
        if existing is not None:
            if existing.provider_order_id and existing.status in {
                PaymentStatus.CREATED,
                PaymentStatus.FAILED,
            }:
                # Retry against the same Razorpay order. The amount is fixed at
                # creation, so a changed total must not silently reuse it.
                if existing.amount != order.total:
                    raise ConflictError(
                        "The order total changed after the payment was created",
                        error_code="payment_amount_mismatch",
                    )
                order.payment_status = PaymentStatus.CREATED
                self._set_failed_attempt_open(existing)
                await self.session.flush()
                return existing
            raise ConflictError(
                "A payment for this order already exists",
                error_code="payment_already_exists",
                details={"status": existing.status.value},
            )

        result = await self.gateway.create_order(
            amount_paise=to_paise(order.total),
            receipt=str(order.id),
            notes={"order_id": str(order.id)},
        )

        payment = Payment(
            order_id=order.id,
            provider="razorpay",
            provider_order_id=str(result["id"]),
            amount=order.total,
            currency=str(result.get("currency") or "INR"),
            status=PaymentStatus.CREATED,
        )
        await self.payments.create(payment)
        order.payment_status = PaymentStatus.CREATED
        await self.session.flush()

        logger.info(
            "payment.order_created",
            order_id=str(order.id),
            payment_id=str(payment.id),
            razorpay_order_id=payment.provider_order_id,
            amount=str(payment.amount),
        )
        return payment

    # ---------------------------------------------------------------- verify
    async def verify(
        self, user_id: uuid.UUID, order_id: uuid.UUID, payload: PaymentVerifyIn
    ) -> tuple[Order, Payment]:
        """Verify a checkout callback and mark the order paid.

        ``order_id`` is from the URL and ``razorpay_order_id`` from the browser:
        both must point at the same payment. A mismatch is a 404, exactly like a
        nonexistent payment, so the endpoint cannot confirm which provider order
        ids exist.
        """
        order = await self.order_service.get(user_id, order_id)
        payment = await self.payments.get_by_provider_order_id(
            payload.razorpay_order_id, for_update=True
        )
        if payment is None or payment.order_id != order.id:
            raise NotFoundError("Payment not found", error_code="payment_not_found")

        if payment.status is PaymentStatus.PAID:
            if (
                payment.provider_payment_id
                and payment.provider_payment_id != payload.razorpay_payment_id
            ):
                raise BadRequestError(
                    "This payment has already been confirmed with a different id",
                    error_code="payment_signature_invalid",
                )
            return await self._reload_order(order.id), payment

        if payment.status is PaymentStatus.REFUNDED:
            raise ConflictError(
                "This payment has already been refunded",
                error_code="payment_already_refunded",
            )

        key_secret = self._key_secret()
        if not verify_checkout_signature(
            payload.razorpay_order_id,
            payload.razorpay_payment_id,
            payload.razorpay_signature,
            key_secret,
        ):
            logger.warning(
                "payment.signature_invalid",
                order_id=str(order.id),
                razorpay_order_id=payload.razorpay_order_id,
            )
            raise BadRequestError(
                "Payment signature verification failed",
                error_code="payment_signature_invalid",
            )

        order = await self._mark_paid(
            order,
            payment,
            provider_payment_id=payload.razorpay_payment_id,
            signature_verified=True,
            note="Payment captured (Razorpay)",
        )
        logger.info(
            "payment.verified",
            order_id=str(order.id),
            payment_id=str(payment.id),
            razorpay_payment_id=payment.provider_payment_id,
        )
        return order, payment

    # --------------------------------------------------------------- webhook
    async def handle_webhook(
        self, raw_body: bytes, signature: str | None
    ) -> WebhookAck:
        """Verify and apply a Razorpay webhook.

        Unknown events and events for unknown orders are acknowledged with
        ``handled: false`` and a 200: returning an error would make Razorpay
        retry forever over something this deployment cannot act on.
        """
        if not signature:
            raise BadRequestError(
                "Missing webhook signature", error_code="payment_signature_invalid"
            )

        webhook_secret = self._webhook_secret()
        if not verify_webhook_signature(raw_body, signature, webhook_secret):
            logger.warning("payment.webhook_signature_invalid")
            raise BadRequestError(
                "Webhook signature verification failed",
                error_code="payment_signature_invalid",
            )

        try:
            payload = json.loads(raw_body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise BadRequestError(
                "Webhook body is not valid JSON", error_code="invalid_webhook_payload"
            ) from exc
        if not isinstance(payload, dict):
            raise BadRequestError(
                "Webhook body is not valid JSON", error_code="invalid_webhook_payload"
            )

        event = str(payload.get("event") or "")
        if event in REFUND_EVENTS:
            return await self._handle_refund_webhook(event, payload)
        payment_entity = (
            payload.get("payload", {}).get("payment", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )
        order_entity = (
            payload.get("payload", {}).get("order", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )
        if not isinstance(payment_entity, dict):
            payment_entity = {}
        if not isinstance(order_entity, dict):
            order_entity = {}

        provider_order_id = payment_entity.get("order_id") or order_entity.get("id")
        if not provider_order_id:
            logger.info(
                "payment.webhook_unhandled", webhook_event=event, reason="no_order_id"
            )
            return WebhookAck(event=event, handled=False)

        payment = await self.payments.get_by_provider_order_id(
            str(provider_order_id), for_update=True
        )
        if payment is None:
            logger.warning(
                "payment.webhook_unknown_order",
                webhook_event=event,
                razorpay_order_id=str(provider_order_id),
            )
            return WebhookAck(event=event, handled=False)

        order = await self.order_repository.get_any_by_id(payment.order_id)
        if order is None:
            # The payment cascades with its order; this is only reachable if a
            # webhook raced a delete.
            return WebhookAck(event=event, handled=False, status=payment.status)

        if event in PAID_EVENTS:
            if payment.status is PaymentStatus.REFUNDED:
                logger.warning(
                    "payment.webhook_after_refund",
                    order_id=str(order.id),
                    webhook_event=event,
                )
                return WebhookAck(event=event, handled=False, status=payment.status)
            provider_payment_id = payment_entity.get("id")
            payment.method = (
                str(payment_entity.get("method"))
                if payment_entity.get("method")
                else payment.method
            )
            order = await self._mark_paid(
                order,
                payment,
                provider_payment_id=(
                    str(provider_payment_id) if provider_payment_id else None
                ),
                signature_verified=False,
                note=f"Payment captured ({event})",
            )
            logger.info(
                "payment.webhook_captured",
                order_id=str(order.id),
                webhook_event=event,
                payment_id=str(payment.id),
            )
            return WebhookAck(event=event, handled=True, status=payment.status)

        if event in FAILED_EVENTS:
            if payment.status in {PaymentStatus.PAID, PaymentStatus.REFUNDED}:
                # Never downgrade a successful payment from a late/duplicate
                # failure event.
                return WebhookAck(event=event, handled=False, status=payment.status)
            await self._mark_failed(payment, order, payment_entity)
            logger.info(
                "payment.webhook_failed",
                order_id=str(order.id),
                webhook_event=event,
                payment_id=str(payment.id),
            )
            return WebhookAck(event=event, handled=True, status=payment.status)

        logger.info("payment.webhook_ignored", webhook_event=event)
        return WebhookAck(event=event, handled=False, status=payment.status)

    async def _handle_refund_webhook(
        self, event: str, payload: dict
    ) -> WebhookAck:
        """Apply a ``refund.*`` event to the durable refund history.

        Refund payloads need not carry our order id, so they are matched on the
        provider refund id first and the provider payment id second. A failure
        never downgrades a refund the provider already processed.
        """
        refund_entity = (
            payload.get("payload", {}).get("refund", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )
        if not isinstance(refund_entity, dict):
            refund_entity = {}
        provider_refund_id = str(refund_entity.get("id") or "")
        if not provider_refund_id:
            logger.info(
                "payment.refund_webhook_unhandled",
                webhook_event=event,
                reason="no_refund_id",
            )
            return WebhookAck(event=event, handled=False)

        refund = await self.payments.get_refund_by_provider_id(
            provider_refund_id, for_update=True
        )
        if refund is None:
            return await self._record_webhook_refund(
                event, refund_entity, provider_refund_id
            )

        payment = await self.payments.get_by_id(refund.payment_id, for_update=True)
        if payment is None:  # pragma: no cover - cascades with the payment
            return WebhookAck(event=event, handled=False)

        failure_reason = self._refund_failure_reason(refund_entity)
        if event == "refund.failed":
            if refund.status is RefundStatus.PROCESSED:
                logger.warning(
                    "payment.refund_webhook_downgrade_ignored",
                    payment_id=str(payment.id),
                    refund_id=provider_refund_id,
                )
                return WebhookAck(event=event, handled=False, status=payment.status)
            refund.status = RefundStatus.FAILED
            refund.failure_reason = failure_reason
            refund.processed_at = None
        else:
            if refund.status is RefundStatus.FAILED:
                # A rejected attempt the provider later accepted: apply the
                # amount that was not counted when the failure was recorded.
                self._apply_refund_amount(
                    payment,
                    refund.amount,
                    provider_refund_id,
                    processed_at=datetime.now(timezone.utc),
                )
            if event == "refund.processed":
                refund.status = RefundStatus.PROCESSED
                refund.processed_at = datetime.now(timezone.utc)
                if payment.refund_amount >= payment.amount:
                    payment.status = PaymentStatus.REFUNDED
            refund.failure_reason = None
        await self.session.flush()
        await self._sync_order_payment_status(payment)
        logger.info(
            "payment.refund_webhook_updated",
            webhook_event=event,
            payment_id=str(payment.id),
            refund_id=provider_refund_id,
            status=payment.status,
        )
        return WebhookAck(event=event, handled=True, status=payment.status)

    async def _record_webhook_refund(
        self, event: str, entity: dict, provider_refund_id: str
    ) -> WebhookAck:
        provider_payment_id = entity.get("payment_id")
        if not provider_payment_id:
            logger.info(
                "payment.refund_webhook_unhandled",
                webhook_event=event,
                reason="no_payment_id",
            )
            return WebhookAck(event=event, handled=False)
        payment = await self.payments.get_by_provider_payment_id(
            str(provider_payment_id), for_update=True
        )
        if payment is None:
            logger.warning(
                "payment.refund_webhook_unknown_payment",
                webhook_event=event,
                provider_payment_id=str(provider_payment_id),
            )
            return WebhookAck(event=event, handled=False)
        amount = self._refund_amount(entity)
        if amount is None:
            return WebhookAck(event=event, handled=False, status=payment.status)

        if event == "refund.failed":
            status = RefundStatus.FAILED
        elif event == "refund.created":
            status = RefundStatus.PENDING
        else:
            status = RefundStatus.PROCESSED
        now = datetime.now(timezone.utc)
        refund = PaymentRefund(
            payment_id=payment.id,
            provider_refund_id=provider_refund_id,
            amount=amount,
            status=status,
            reason="webhook",
            note=f"Recorded from {event}",
            failure_reason=(
                self._refund_failure_reason(entity)
                if status is RefundStatus.FAILED
                else None
            ),
            processed_at=now if status is RefundStatus.PROCESSED else None,
        )
        await self.payments.create_refund(refund)
        if status is not RefundStatus.FAILED:
            self._apply_refund_amount(
                payment, amount, provider_refund_id, processed_at=now
            )
            if (
                status is RefundStatus.PROCESSED
                and payment.refund_amount >= payment.amount
            ):
                payment.status = PaymentStatus.REFUNDED
        await self.session.flush()
        await self._sync_order_payment_status(payment)
        logger.info(
            "payment.refund_webhook_recorded",
            webhook_event=event,
            payment_id=str(payment.id),
            refund_id=provider_refund_id,
            amount=str(amount),
        )
        return WebhookAck(event=event, handled=True, status=payment.status)

    # ---------------------------------------------------------------- refund
    async def refund(
        self, user_id: uuid.UUID, order_id: uuid.UUID
    ) -> tuple[Order, Payment]:
        """Refund the full captured payment and cancel the order."""
        return await self._refund(
            order_id,
            user_id,
            owner_id=user_id,
            reason="customer_cancelled",
            note=None,
            amount=None,
            idempotency_key=None,
        )

    async def admin_refund(
        self,
        admin_id: uuid.UUID,
        order_id: uuid.UUID,
        *,
        note: str | None = None,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[Order, Payment]:
        """Refund a captured payment (admin).

        ``amount``, when given, is a partial refund in rupees and must not
        exceed the payment's remaining refundable amount. A partial refund
        records the gateway refund reference without cancelling the order. When
        omitted (or equal to the remaining amount) the payment is fully
        refunded and the order is cancelled.
        """
        return await self._refund(
            order_id,
            admin_id,
            owner_id=None,
            reason="admin_refund",
            note=note or "Refunded by administrator",
            amount=amount,
            idempotency_key=idempotency_key,
        )

    async def _refund(
        self,
        order_id: uuid.UUID,
        actor_id: uuid.UUID,
        *,
        owner_id: uuid.UUID | None,
        reason: str,
        note: str | None,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[Order, Payment]:
        if owner_id is None:
            order = await self.order_service.orders.get_any_by_id(
                order_id, for_update=True
            )
        else:
            order = await self.order_service.orders.get_by_id(
                owner_id, order_id, for_update=True
            )
        if order is None:
            raise NotFoundError("Order not found", error_code="order_not_found")
        payment = await self.payments.get_by_order_id(order_id, for_update=True)
        if payment is None:
            raise ConflictError(
                "This order has no captured payment to refund",
                error_code="payment_not_refundable",
            )
        if idempotency_key:
            existing = await self.payments.get_refund_by_idempotency(
                payment.id, idempotency_key
            )
            if existing is not None:
                logger.info(
                    "payment.refund_idempotent_replay",
                    order_id=str(order.id),
                    payment_id=str(payment.id),
                    refund_id=existing.provider_refund_id,
                    idempotency_key=idempotency_key,
                )
                return order, payment
        if payment.status is PaymentStatus.REFUNDED:
            if owner_id is None and order.status is OrderStatus.CANCELLED:
                return order, payment
            raise ConflictError(
                "This order has no captured payment to refund",
                error_code="payment_not_refundable",
            )
        if payment.status is not PaymentStatus.PAID:
            raise ConflictError(
                "This order has no captured payment to refund",
                error_code="payment_not_refundable",
            )
        if order.status not in CANCELLABLE_STATUSES:
            raise ConflictError(
                f"An order that is {order.status.value} can no longer be cancelled",
                error_code="order_not_cancellable",
                details={"status": order.status.value},
            )
        if not payment.provider_payment_id:
            raise ConflictError(
                "The provider payment id is missing; the refund cannot be issued",
                error_code="payment_not_refundable",
            )

        refundable = (payment.amount - payment.refund_amount).quantize(
            Decimal("0.01")
        )
        if amount is None:
            amount_to_refund = refundable
        else:
            amount_to_refund = amount.quantize(Decimal("0.01"))
            if amount_to_refund <= 0:
                raise ConflictError(
                    "Refund amount must be positive",
                    error_code="invalid_refund_amount",
                )
            if amount_to_refund > refundable:
                raise ConflictError(
                    f"Refund amount exceeds the remaining {refundable}",
                    error_code="refund_amount_exceeds_remaining",
                    details={"refundable": str(refundable), "requested": str(amount)},
                )

        # The gateway is called first and its confirmation is authoritative:
        # the payment is only marked refunded after a successful provider call.
        result = await self.gateway.refund(
            provider_payment_id=payment.provider_payment_id,
            amount_paise=to_paise(amount_to_refund),
            notes={"order_id": str(order.id), "reason": reason},
        )

        raw_status = str(result.get("status") or "").lower()
        refund_status = (
            RefundStatus.PENDING
            if raw_status in {"pending", "created"}
            else RefundStatus.PROCESSED
        )
        now = datetime.now(timezone.utc)
        refund = PaymentRefund(
            payment_id=payment.id,
            provider_refund_id=str(result.get("id") or "") or None,
            amount=amount_to_refund,
            status=refund_status,
            reason=reason,
            note=note,
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            processed_at=now if refund_status is RefundStatus.PROCESSED else None,
        )
        await self.payments.create_refund(refund)
        self._apply_refund_amount(
            payment,
            amount_to_refund,
            refund.provider_refund_id,
            processed_at=now,
        )
        await self.session.flush()

        fully_refunded = payment.refund_amount >= payment.amount
        if fully_refunded and refund_status is RefundStatus.PROCESSED:
            payment.status = PaymentStatus.REFUNDED
            order.payment_status = PaymentStatus.REFUNDED
            cancelled = await self.order_service.advance(
                order,
                OrderStatus.CANCELLED,
                changed_by=actor_id,
                note=note or "Refunded and cancelled",
            )
        else:
            # Partial (or provider-pending) refund: the order stays live and
            # keeps its payment status; only the refund ledger and cumulative
            # amount move. Order cancellation waits for the provider to
            # confirm a full refund.
            cancelled = order
            logger.info(
                "payment.partially_refunded",
                order_id=str(order.id),
                payment_id=str(payment.id),
                refund_id=payment.provider_refund_id,
                amount=str(amount_to_refund),
                cumulative=str(payment.refund_amount),
                reason=reason,
            )
        logger.info(
            "payment.refunded",
            order_id=str(order.id),
            payment_id=str(payment.id),
            refund_id=payment.provider_refund_id,
            reason=reason,
        )
        return cancelled, payment

    # ------------------------------------------------------------- internals
    async def _mark_paid(
        self,
        order: Order,
        payment: Payment,
        *,
        provider_payment_id: str | None,
        signature_verified: bool,
        note: str,
    ) -> Order:
        if payment.status is PaymentStatus.PAID:
            return order

        if provider_payment_id:
            if (
                payment.provider_payment_id
                and payment.provider_payment_id != provider_payment_id
            ):
                logger.warning(
                    "payment.provider_payment_id_mismatch",
                    order_id=str(order.id),
                    existing=payment.provider_payment_id,
                    incoming=provider_payment_id,
                )
                raise BadRequestError(
                    "The payment id does not match this payment",
                    error_code="payment_signature_invalid",
                )
            payment.provider_payment_id = provider_payment_id

        payment.status = PaymentStatus.PAID
        payment.signature_verified = payment.signature_verified or signature_verified
        payment.paid_at = datetime.now(timezone.utc)
        payment.failure_code = None
        payment.failure_reason = None
        order.payment_status = PaymentStatus.PAID
        await self.session.flush()

        if order.status is OrderStatus.PENDING:
            order = await self.order_service.advance(
                order,
                OrderStatus.CONFIRMED,
                changed_by=None,
                note=note,
            )
        elif order.status is OrderStatus.CANCELLED:
            # A capture after cancellation needs a refund, but confirming a
            # cancelled order would be worse. Leave the financial record intact
            # and make the anomaly loud in the logs.
            logger.error(
                "payment.captured_after_cancel",
                order_id=str(order.id),
                payment_id=str(payment.id),
            )
        return order

    async def _mark_failed(
        self, payment: Payment, order: Order, entity: dict
    ) -> None:
        payment.status = PaymentStatus.FAILED
        payment.failed_at = datetime.now(timezone.utc)
        error = entity.get("error") if isinstance(entity.get("error"), dict) else {}
        payment.failure_code = (
            str(error.get("code"))[:100]
            if error.get("code")
            else None
        )
        payment.failure_reason = (
            str(error.get("description") or error.get("reason"))[:255]
            if (error.get("description") or error.get("reason"))
            else None
        )
        order.payment_status = PaymentStatus.FAILED
        await self.session.flush()

    @staticmethod
    def _refund_amount(entity: dict) -> Decimal | None:
        """Razorpay quotes refund amounts in paise; convert without floats."""
        raw = entity.get("amount")
        if raw is None:
            return None
        try:
            paise = int(raw)
        except (TypeError, ValueError):
            return None
        if paise <= 0:
            return None
        return (Decimal(paise) / Decimal(100)).quantize(Decimal("0.01"))

    @staticmethod
    def _refund_failure_reason(entity: dict) -> str | None:
        error = entity.get("error") if isinstance(entity.get("error"), dict) else {}
        text = error.get("description") or error.get("reason")
        return str(text)[:255] if text else None

    def _apply_refund_amount(
        self,
        payment: Payment,
        amount: Decimal,
        provider_refund_id: str | None,
        *,
        processed_at: datetime | None,
    ) -> None:
        """Add a confirmed refund to the payment without over-refunding it."""
        remaining = (payment.amount - payment.refund_amount).quantize(
            Decimal("0.01")
        )
        if remaining < 0:
            remaining = Decimal("0.00")
        applied = amount if amount <= remaining else remaining
        payment.refund_amount = (payment.refund_amount + applied).quantize(
            Decimal("0.01")
        )
        if provider_refund_id:
            payment.provider_refund_id = provider_refund_id
        payment.refunded_at = processed_at or datetime.now(timezone.utc)

    async def _sync_order_payment_status(self, payment: Payment) -> None:
        if payment.status is not PaymentStatus.REFUNDED:
            return
        order = await self.order_repository.get_any_by_id(payment.order_id)
        if order is not None and order.payment_status is not PaymentStatus.REFUNDED:
            order.payment_status = PaymentStatus.REFUNDED
            await self.session.flush()

    @staticmethod
    def _set_failed_attempt_open(payment: Payment) -> None:
        """A retry reuses the provider order, so clear the previous failure."""
        payment.status = PaymentStatus.CREATED
        payment.failed_at = None
        payment.failure_code = None
        payment.failure_reason = None

    async def _lock_order(self, order_id: uuid.UUID) -> None:
        await self.session.execute(
            select(Order.id).where(Order.id == order_id).with_for_update()
        )

    async def _reload_order(self, order_id: uuid.UUID) -> Order:
        order = await self.order_repository.get_any_by_id(order_id)
        if order is None:  # pragma: no cover - the caller already loaded it
            raise NotFoundError("Order not found", error_code="order_not_found")
        return order

    def _key_secret(self) -> str:
        secret = self.settings.RAZORPAY_KEY_SECRET
        if secret is None:
            raise ServiceUnavailableError(
                "Online payments are not configured",
                error_code="payments_not_configured",
            )
        return secret.get_secret_value()

    def _webhook_secret(self) -> str:
        secret = self.settings.RAZORPAY_WEBHOOK_SECRET
        if secret is None:
            raise ServiceUnavailableError(
                "Payment webhooks are not configured",
                error_code="payments_not_configured",
            )
        return secret.get_secret_value()


__all__ = [
    "PaymentService",
    "compute_checkout_signature",
    "compute_webhook_signature",
    "verify_checkout_signature",
    "verify_webhook_signature",
]
