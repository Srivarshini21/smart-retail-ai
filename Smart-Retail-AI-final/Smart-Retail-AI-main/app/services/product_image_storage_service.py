from __future__ import annotations

import hashlib
import logging
import mimetypes
from datetime import datetime
from pathlib import Path, PurePath
from urllib.parse import quote
from uuid import uuid4

from app.config import settings
from app.services.azure_blob_storage_service import (
    ALLOWED_EXTENSIONS,
    ALLOWED_MIME_TYPES,
    MAX_IMAGE_BYTES,
    AzureBlobStorageError,
    UploadedBlob,
    azure_blob_storage_service,
)


logger = logging.getLogger(__name__)

LOCAL_UPLOAD_DIR = Path(__file__).resolve().parents[1] / "uploads" / "products"
LOCAL_URL_PREFIX = "/uploads/products"
LOCAL_BLOB_PREFIX = "local-product-image-"


class LocalProductImageStorageService:
    def __init__(self, upload_dir: Path = LOCAL_UPLOAD_DIR):
        self.upload_dir = upload_dir
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    def upload_product_image(self, file_bytes: bytes, filename: str, content_type: str | None) -> UploadedBlob:
        clean_name = self._safe_filename(filename)
        extension = self._extension(clean_name)
        detected_content_type = self._validate_image(file_bytes, extension, content_type)
        sha256 = hashlib.sha256(file_bytes).hexdigest()
        filename_stem = clean_name.rsplit(".", 1)[0] if "." in clean_name else clean_name
        blob_name = (
            f"{LOCAL_BLOB_PREFIX}{filename_stem[:64]}-"
            f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:12]}.{extension}"
        )
        file_path = self._file_path(blob_name)
        file_path.write_bytes(file_bytes)
        logger.warning("Azure Storage is not configured; saved product image locally: %s", file_path)
        return UploadedBlob(
            url=f"{LOCAL_URL_PREFIX}/{quote(blob_name)}",
            blob_name=blob_name,
            content_type=detected_content_type,
            size=len(file_bytes),
            sha256=sha256,
            duplicate=False,
        )

    def delete_blob(self, blob_name: str) -> bool:
        file_path = self._file_path(blob_name)
        if not file_path.exists():
            logger.info("Local product image already missing: %s", file_path)
            return False
        file_path.unlink()
        logger.info("Deleted local product image: %s", file_path)
        return True

    def owns_blob(self, blob_name: str | None) -> bool:
        return bool(blob_name and PurePath(blob_name).name.startswith(LOCAL_BLOB_PREFIX))

    def _validate_image(self, file_bytes: bytes, extension: str, content_type: str | None) -> str:
        if not file_bytes:
            raise AzureBlobStorageError("Image file is empty.", status_code=400)
        if len(file_bytes) > MAX_IMAGE_BYTES:
            raise AzureBlobStorageError("Image must be 5MB or smaller.", status_code=400)
        if extension not in ALLOWED_EXTENSIONS:
            raise AzureBlobStorageError("Only JPG, JPEG, PNG, and WEBP images are supported.", status_code=400)

        normalized_content_type = (content_type or mimetypes.guess_type(f"file.{extension}")[0] or "").lower()
        if normalized_content_type == "image/jpg":
            normalized_content_type = "image/jpeg"
        if normalized_content_type not in ALLOWED_MIME_TYPES:
            raise AzureBlobStorageError("Unsupported image MIME type.", status_code=400)

        if extension in {"jpg", "jpeg"} and not file_bytes.startswith(b"\xff\xd8\xff"):
            raise AzureBlobStorageError("Invalid JPEG image content.", status_code=400)
        if extension == "png" and not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AzureBlobStorageError("Invalid PNG image content.", status_code=400)
        if extension == "webp" and not (file_bytes.startswith(b"RIFF") and file_bytes[8:12] == b"WEBP"):
            raise AzureBlobStorageError("Invalid WEBP image content.", status_code=400)

        return normalized_content_type

    def _safe_filename(self, filename: str) -> str:
        name = PurePath(filename or "product-image").name
        safe = "".join(char if char.isalnum() or char in {".", "-", "_"} else "-" for char in name)
        return safe.strip(".-_") or f"product-image-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"

    def _extension(self, filename: str) -> str:
        return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    def _file_path(self, blob_name: str) -> Path:
        clean_name = PurePath(blob_name or "").name
        if not clean_name or clean_name in {".", ".."} or not self.owns_blob(clean_name):
            raise AzureBlobStorageError("Invalid image reference.", status_code=400)

        upload_root = self.upload_dir.resolve()
        file_path = (upload_root / clean_name).resolve()
        if file_path.parent != upload_root:
            raise AzureBlobStorageError("Invalid image reference.", status_code=400)
        return file_path


class ProductImageStorageService:
    def __init__(self):
        self.local_storage = LocalProductImageStorageService()

    def azure_configured(self) -> bool:
        return bool((settings.azure_storage_connection_string or "").strip())

    def upload_product_image(self, file_bytes: bytes, filename: str, content_type: str | None) -> UploadedBlob:
        if self.azure_configured():
            return azure_blob_storage_service.upload_product_image(file_bytes, filename, content_type)
        return self.local_storage.upload_product_image(file_bytes, filename, content_type)

    def upload_local_product_image(self, file_bytes: bytes, filename: str, content_type: str | None) -> UploadedBlob:
        return self.local_storage.upload_product_image(file_bytes, filename, content_type)

    def delete_blob(self, blob_name: str | None) -> bool:
        if not blob_name:
            return False
        if self.local_storage.owns_blob(blob_name):
            return self.local_storage.delete_blob(blob_name)
        if self.azure_configured():
            return azure_blob_storage_service.delete_blob(blob_name)

        logger.warning(
            "Azure Storage is not configured; skipped remote product image delete for %s",
            blob_name,
        )
        return False


product_image_storage_service = ProductImageStorageService()
