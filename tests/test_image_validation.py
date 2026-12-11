"""Unit tests for the image magic-byte/extension/content-type validator."""
from __future__ import annotations

import pytest

from app.core.exceptions import ValidationError
from app.services.image_validation import validate_image_upload

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 48
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 48
WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"0" * 32
GIF = b"GIF89a" + b"0" * 32


def test_accepts_supported_formats() -> None:
    assert validate_image_upload(
        JPEG, filename="a.jpeg", content_type="image/jpeg", max_bytes=1000
    ) == (".jpg", "image/jpeg")
    assert validate_image_upload(
        PNG, filename="a.png", content_type="image/png", max_bytes=1000
    ) == (".png", "image/png")
    assert validate_image_upload(
        WEBP, filename="a.webp", content_type="image/webp", max_bytes=1000
    ) == (".webp", "image/webp")
    assert validate_image_upload(
        GIF, filename="a.gif", content_type="image/gif", max_bytes=1000
    ) == (".gif", "image/gif")


@pytest.mark.parametrize(
    ("data", "filename", "content_type", "code"),
    [
        (b"", "a.jpg", "image/jpeg", "image_empty"),
        (b"<svg></svg>", "a.svg", "image/svg+xml", "unsupported_image_type"),
        (JPEG, "a.jpg", "image/png", "image_type_mismatch"),
        (PNG, "a.jpg", "image/jpeg", "image_type_mismatch"),
        (b"not an image", "a.jpg", "image/jpeg", "invalid_image_content"),
    ],
)
def test_rejects_bad_uploads(
    data: bytes, filename: str, content_type: str, code: str
) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_image_upload(
            data, filename=filename, content_type=content_type, max_bytes=1000
        )
    assert exc.value.error_code == code


def test_enforces_size() -> None:
    with pytest.raises(ValidationError) as exc:
        validate_image_upload(
            JPEG, filename="a.jpg", content_type="image/jpeg", max_bytes=3
        )
    assert exc.value.error_code == "image_too_large"
