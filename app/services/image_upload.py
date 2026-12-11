"""Read an uploaded image and validate it in one place.

Kept out of the routers so the product and category upload endpoints enforce
exactly the same limits and error codes.
"""
from __future__ import annotations

from fastapi import UploadFile

from ..core.config import Settings
from ..core.exceptions import ValidationError
from .image_validation import validate_image_upload


async def read_validated_upload(
    upload: UploadFile, settings: Settings
) -> tuple[bytes, str, str]:
    """Return ``(data, canonical_extension, canonical_content_type)``.

    Reads at most one byte beyond the limit, so an oversized upload is rejected
    without buffering an unbounded file in memory.
    """
    data = await upload.read(settings.MAX_IMAGE_BYTES + 1)
    if len(data) > settings.MAX_IMAGE_BYTES:
        raise ValidationError(
            f"Images must be {settings.MAX_IMAGE_BYTES // (1024 * 1024)} MB or smaller",
            error_code="image_too_large",
            details={"max_bytes": settings.MAX_IMAGE_BYTES},
        )
    extension, content_type = validate_image_upload(
        data,
        filename=upload.filename,
        content_type=upload.content_type,
        max_bytes=settings.MAX_IMAGE_BYTES,
    )
    return data, extension, content_type


__all__ = ["read_validated_upload"]
