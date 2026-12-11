"""Object storage for catalogue imagery.

The database never stores image bytes. This module is the single seam between
the API and wherever those bytes live:

* :class:`CloudinaryImageStorage` is used when the three Cloudinary settings are
  present. Cloudinary is production object storage: uploads are signed with the
  API secret and the returned ``secure_url`` is what the catalogue stores.
* :class:`LocalImageStorage` writes under ``settings.UPLOAD_DIR`` and is served
  by FastAPI's ``StaticFiles`` mount, so local development needs no account.

Both URLs are absolute or root-relative, which is all the existing
``image_url`` validation accepts.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from ..core.config import Settings, get_settings
from ..core.exceptions import ServiceUnavailableError
from ..core.logging import get_logger

logger = get_logger(__name__)

_CLOUDINARY_TIMEOUT = 20.0


@dataclass(frozen=True, slots=True)
class StoredImage:
    """The result of persisting one image."""

    url: str
    key: str
    filename: str
    content_type: str
    size: int


class ImageStorage(Protocol):
    """Minimal storage contract the upload endpoints depend on."""

    async def save(
        self, data: bytes, *, filename: str, content_type: str, folder: str
    ) -> StoredImage: ...

    async def delete(self, key: str) -> None: ...


def _safe_folder(folder: str) -> str:
    return "/".join(
        part for part in folder.strip("/").split("/") if part and part not in {".", ".."}
    )


class LocalImageStorage:
    """Filesystem storage suitable for development and single-node deploys."""

    def __init__(self, root: Path, url_prefix: str) -> None:
        self.root = root
        self.url_prefix = "/" + url_prefix.strip("/")

    async def save(
        self, data: bytes, *, filename: str, content_type: str, folder: str
    ) -> StoredImage:
        folder = _safe_folder(folder)
        suffix = Path(filename).suffix.lower() or ".img"
        key = f"{folder}/{uuid.uuid4().hex}{suffix}"
        target = (self.root / key).resolve()
        # Defence in depth: ``key`` is generated here, but never allow a write
        # outside the media root even if that changes later.
        if self.root.resolve() not in target.parents:
            raise ServiceUnavailableError("Invalid media path")

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        await asyncio.to_thread(_write)
        url = f"{self.url_prefix}/{key}"
        logger.info("image.saved.local", key=key, size=len(data), content_type=content_type)
        return StoredImage(
            url=url,
            key=key,
            filename=Path(key).name,
            content_type=content_type,
            size=len(data),
        )

    async def delete(self, key: str) -> None:
        target = (self.root / key).resolve()
        if self.root.resolve() not in target.parents:
            return
        await asyncio.to_thread(target.unlink, True)
        logger.info("image.deleted.local", key=key)


class CloudinaryImageStorage:
    """Signed Cloudinary uploads over the REST API (no SDK dependency)."""

    def __init__(
        self, cloud_name: str, api_key: str, api_secret: str, folder: str
    ) -> None:
        self.cloud_name = cloud_name
        self.api_key = api_key
        self._api_secret = api_secret
        self.folder = _safe_folder(folder)
        self.base_url = f"https://api.cloudinary.com/v1_1/{cloud_name}"

    def _signature(self, params: dict[str, str]) -> str:
        to_sign = "&".join(f"{key}={params[key]}" for key in sorted(params))
        return hashlib.sha1(f"{to_sign}{self._api_secret}".encode()).hexdigest()

    async def save(
        self, data: bytes, *, filename: str, content_type: str, folder: str
    ) -> StoredImage:
        folder = _safe_folder(f"{self.folder}/{folder}")
        public_id = f"{folder}/{uuid.uuid4().hex}" if folder else uuid.uuid4().hex
        timestamp = str(int(time.time()))
        params = {"public_id": public_id, "timestamp": timestamp}
        payload = {
            **params,
            "api_key": self.api_key,
            "signature": self._signature(params),
        }

        try:
            async with httpx.AsyncClient(timeout=_CLOUDINARY_TIMEOUT) as client:
                response = await client.post(
                    f"{self.base_url}/image/upload",
                    data=payload,
                    files={"file": (filename, data, content_type)},
                )
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("image.upload.cloudinary_failed", exc_info=exc)
            raise ServiceUnavailableError(
                "Image storage is temporarily unavailable",
                error_code="image_storage_unavailable",
            ) from exc

        url = body.get("secure_url") or body.get("url")
        if not url:
            raise ServiceUnavailableError(
                "Image storage returned no URL",
                error_code="image_storage_unavailable",
            )
        key = body.get("public_id") or public_id
        logger.info("image.saved.cloudinary", key=key, size=len(data))
        return StoredImage(
            url=url,
            key=key,
            filename=Path(filename).name,
            content_type=content_type,
            size=int(body.get("bytes") or len(data)),
        )

    async def delete(self, key: str) -> None:
        timestamp = str(int(time.time()))
        params = {"public_id": key, "timestamp": timestamp}
        payload = {
            **params,
            "api_key": self.api_key,
            "signature": self._signature(params),
        }
        try:
            async with httpx.AsyncClient(timeout=_CLOUDINARY_TIMEOUT) as client:
                response = await client.post(
                    f"{self.base_url}/image/destroy", data=payload
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            # Deleting an asset is best-effort: the database row is already gone
            # and a stale object is not worth failing the request over.
            logger.warning("image.delete.cloudinary_failed", key=key, exc_info=exc)
            return
        logger.info("image.deleted.cloudinary", key=key)


def get_image_storage(settings: Settings | None = None) -> ImageStorage:
    """Pick Cloudinary when configured, otherwise local disk storage."""
    settings = settings or get_settings()
    if (
        settings.CLOUDINARY_CLOUD_NAME
        and settings.CLOUDINARY_API_KEY
        and settings.CLOUDINARY_API_SECRET
    ):
        return CloudinaryImageStorage(
            cloud_name=settings.CLOUDINARY_CLOUD_NAME,
            api_key=settings.CLOUDINARY_API_KEY.get_secret_value(),
            api_secret=settings.CLOUDINARY_API_SECRET.get_secret_value(),
            folder=settings.CLOUDINARY_FOLDER,
        )
    return LocalImageStorage(Path(settings.UPLOAD_DIR), settings.UPLOAD_URL_PREFIX)


__all__ = [
    "CloudinaryImageStorage",
    "ImageStorage",
    "LocalImageStorage",
    "StoredImage",
    "get_image_storage",
]
