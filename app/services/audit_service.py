"""Administrative audit trail writes."""
from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.admin_audit_log import AdminAuditLog
from ..models.user import User


class AuditService:
    """Append a durable record for a sensitive administrative action."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        *,
        actor: User,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        details: dict[str, Any] | None = None,
        request: Request | None = None,
    ) -> AdminAuditLog:
        forwarded = request.headers.get("x-forwarded-for") if request else None
        ip_address = (
            forwarded.split(",")[0].strip()
            if forwarded
            else (request.client.host if request and request.client else None)
        )
        entry = AdminAuditLog(
            actor_id=actor.id,
            actor_email=actor.email,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details or {},
            ip_address=ip_address,
            user_agent=request.headers.get("user-agent")[:500] if request else None,
        )
        self.session.add(entry)
        await self.session.flush()
        return entry
