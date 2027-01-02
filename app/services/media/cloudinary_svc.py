"""Cloudinary Free Tier media upload and Instagram CDN caching service."""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

import cloudinary
import cloudinary.api
import cloudinary.uploader
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import get_redis
from app.models.message import MediaCache

logger = logging.getLogger(__name__)


def configure_cloudinary() -> bool:
    """Configure Cloudinary SDK if credentials are present."""
    settings = get_settings()
    if not (
        settings.CLOUDINARY_CLOUD_NAME
        and settings.CLOUDINARY_API_KEY
        and settings.CLOUDINARY_API_SECRET
    ):
        return False
    cloudinary.config(
        cloud_name=settings.CLOUDINARY_CLOUD_NAME,
        api_key=settings.CLOUDINARY_API_KEY,
        api_secret=settings.CLOUDINARY_API_SECRET,
        secure=True,
    )
    return True


async def upload_bytes_to_cloudinary(
    file_bytes: bytes,
    *,
    folder: str = "instaflow",
    resource_type: str = "auto",
    public_id: str | None = None,
) -> str:
    """Upload raw bytes to Cloudinary in a threadpool and return the HTTPS secure_url."""
    if not configure_cloudinary():
        raise RuntimeError("Cloudinary credentials are not configured.")

    def _upload() -> dict[str, Any]:
        options: dict[str, Any] = {"folder": folder, "resource_type": resource_type}
        if public_id:
            options["public_id"] = public_id
        res: dict[str, Any] = cloudinary.uploader.upload(file_bytes, **options)
        return res

    result = await asyncio.to_thread(_upload)
    return str(result["secure_url"])


async def cache_instagram_media(
    db: AsyncSession,
    mid: str,
    ig_cdn_url: str,
    media_type: str = "image",
) -> str:
    """Download expiring Instagram CDN media and persist it permanently on Cloudinary."""
    existing = await db.scalar(select(MediaCache).where(MediaCache.mid == mid))
    if existing is not None:
        return existing.cloudinary_url

    if not configure_cloudinary():
        return ig_cdn_url  # Graceful fallback if Cloudinary isn't configured yet

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(ig_cdn_url)
        resp.raise_for_status()
        file_bytes = resp.content

    res_type = "video" if media_type in ("video", "audio") else "image"
    secure_url = await upload_bytes_to_cloudinary(
        file_bytes,
        folder="instaflow/inbox_cache",
        resource_type=res_type,
    )

    db.add(
        MediaCache(
            mid=mid,
            cloudinary_url=secure_url,
            media_type=media_type,
            fetched_at=datetime.now(UTC),
        )
    )
    await db.commit()
    return secure_url


USAGE_SECONDS = 600


async def storage_usage() -> dict[str, Any] | None:
    """How full the file storage is, for every project together. Asked at most every 10 minutes
    (a failure: every minute), because Cloudinary only updates it now and then anyway."""
    redis = get_redis()
    key = "instaflow:cloudinary:usage"
    if kept := await redis.get(key):
        return dict(json.loads(kept)) or None
    out: dict[str, Any] = {}
    if configure_cloudinary():
        try:
            raw = await asyncio.to_thread(cloudinary.api.usage, timeout=8)
            credit = raw.get("credits") or {}
            limit = credit.get("limit")
            out = {
                "bytes": int((raw.get("storage") or {}).get("usage") or 0),
                "viewed_bytes": int((raw.get("bandwidth") or {}).get("usage") or 0),
                # One credit is 1 GB kept, 1 GB looked at in the last 30 days, or 1,000 resizes.
                "used": round(float(credit.get("usage") or 0), 2),
                "limit": float(limit) if limit else None,
                "at_ms": int(time.time() * 1000),
            }
        except Exception as exc:  # noqa: BLE001 - only a number on a page
            logger.warning("Couldn't read the Cloudinary usage: %s", type(exc).__name__)
    await redis.set(key, json.dumps(out), ex=USAGE_SECONDS if out else 60)
    return out or None
