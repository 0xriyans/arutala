import base64
import hashlib
import os
from typing import Optional
import httpx

from app.core.config import settings

_MIME_TO_EXT = {
    "image/webp": "webp",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/avif": "avif",
}


def upload_bytes_to_supabase_storage(
    raw_bytes: bytes,
    filename: str,
    content_type: str = "image/webp",
) -> Optional[str]:
    """
    Upload image bytes directly to Supabase Storage public bucket via REST API.
    Returns the public CDN URL on success, or None if Supabase Storage is not configured.
    """
    supabase_url = (settings.SUPABASE_URL or os.getenv("SUPABASE_URL", "")).rstrip("/")
    service_key = settings.SUPABASE_SERVICE_ROLE_KEY or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    bucket = settings.SUPABASE_STORAGE_BUCKET or os.getenv("SUPABASE_STORAGE_BUCKET", "product-images")

    if not supabase_url or not service_key:
        return None

    upload_url = f"{supabase_url}/storage/v1/object/{bucket}/{filename}"
    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": content_type,
        "x-upsert": "true",
        "cache-control": "31536000",
    }

    with httpx.Client(timeout=20.0) as client:
        resp = client.post(upload_url, content=raw_bytes, headers=headers)
        if resp.status_code in (200, 201):
            return f"{supabase_url}/storage/v1/object/public/{bucket}/{filename}"
        raise RuntimeError(f"Supabase Storage upload failed ({resp.status_code}): {resp.text[:200]}")


def save_base64_image_to_storage(b64_str: str) -> str:
    """
    Decode a data:image/... base64 string and persist it to Supabase Storage (preferred).
    Falls back to local static/images only in local non-serverless environments.
    """
    if not isinstance(b64_str, str) or not b64_str.startswith("data:image"):
        return b64_str

    try:
        header, encoded = b64_str.split(",", 1)
        mime_type = "image/webp"
        if ";" in header and ":" in header:
            mime_type = header.split(":", 1)[1].split(";", 1)[0].strip().lower()
        ext = _MIME_TO_EXT.get(mime_type, "jpg")

        raw_bytes = base64.b64decode(encoded)
        h = hashlib.md5(raw_bytes).hexdigest()[:10]
        filename = f"img_{h}.{ext}"

        public_url = upload_bytes_to_supabase_storage(
            raw_bytes=raw_bytes,
            filename=filename,
            content_type=mime_type,
        )
        if public_url:
            return public_url

        # Local dev fallback when Supabase Storage credentials are not set (never write on Vercel read-only FS)
        if not os.getenv("VERCEL"):
            static_img_dir = os.path.join("static", "images")
            os.makedirs(static_img_dir, exist_ok=True)
            filepath = os.path.join(static_img_dir, filename)
            with open(filepath, "wb") as f:
                f.write(raw_bytes)
            return f"/static/images/{filename}"

        return b64_str
    except Exception as e:
        print("Failed to save base64 image:", e)
        return b64_str
