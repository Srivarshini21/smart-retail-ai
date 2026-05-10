from __future__ import annotations

import logging
import mimetypes
import re
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from sqlalchemy.orm import Session

from app.models import Product
from app.services.azure_blob_storage_service import ALLOWED_MIME_TYPES, MAX_IMAGE_BYTES, AzureBlobStorageError, UploadedBlob
from app.services.product_image_storage_service import product_image_storage_service


logger = logging.getLogger(__name__)

DEFAULT_PRODUCT_IMAGE = "/static/images/default-product.jpg"
DOWNLOAD_TIMEOUT_SECONDS = 15
URL_IMAGE_EXTENSION_BY_MIME = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


class ProductImageService:
    def upload_product_image(self, file_bytes: bytes, filename: str, content_type: str | None) -> UploadedBlob:
        return product_image_storage_service.upload_product_image(file_bytes, filename, content_type)

    def upload_product_image_from_url(self, image_url: str, product_name: str) -> UploadedBlob:
        normalized_url = self._normalize_download_url(image_url)
        request = Request(
            normalized_url,
            headers={
                "User-Agent": "ShopNovaProductImageDownloader/1.0",
                "Accept": "image/avif,image/webp,image/apng,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
            },
        )
        try:
            with urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
                content_type = (response.headers.get_content_type() or "").lower()
                file_bytes = response.read(MAX_IMAGE_BYTES + 1)
        except HTTPError as exc:
            raise AzureBlobStorageError(f"Image URL could not be downloaded ({exc.code}).", status_code=400) from exc
        except URLError as exc:
            raise AzureBlobStorageError("Image URL could not be downloaded.", status_code=400) from exc
        except TimeoutError as exc:
            raise AzureBlobStorageError("Image URL download timed out.", status_code=400) from exc

        if len(file_bytes) > MAX_IMAGE_BYTES:
            raise AzureBlobStorageError("Image must be 5MB or smaller.", status_code=400)

        content_type = self._detect_content_type(file_bytes, content_type)
        extension = URL_IMAGE_EXTENSION_BY_MIME[content_type]
        filename = f"{self._image_filename_stem(product_name)}.{extension}"
        return product_image_storage_service.upload_local_product_image(file_bytes, filename, content_type)

    def attach_uploaded_image(self, product: Product, uploaded: UploadedBlob) -> None:
        product.image = uploaded.url
        product.image_url = uploaded.url
        product.image_blob_name = uploaded.blob_name
        product.image_uploaded_at = datetime.utcnow()

    def clear_product_image(self, product: Product) -> None:
        product.image = DEFAULT_PRODUCT_IMAGE
        product.image_url = None
        product.image_blob_name = None
        product.image_uploaded_at = None

    def delete_product_image(self, db: Session, product: Product) -> dict:
        blob_name = product.image_blob_name
        deleted_from_storage = False

        if blob_name and not self._blob_used_elsewhere(db, blob_name, exclude_product_id=product.id):
            try:
                deleted_from_storage = product_image_storage_service.delete_blob(blob_name)
            except Exception:
                logger.exception("Failed to delete product image blob %s", blob_name)
                raise

        self.clear_product_image(product)
        db.commit()
        return {
            "success": True,
            "deleted_from_storage": deleted_from_storage,
            "product_id": product.id,
        }

    def delete_blob_reference(self, db: Session, image_id: str) -> dict:
        product = None
        if str(image_id).isdigit():
            product = db.query(Product).filter(Product.id == int(image_id)).first()
        if not product:
            product = db.query(Product).filter(Product.image_blob_name == image_id).first()

        if product:
            return self.delete_product_image(db, product)

        deleted_from_storage = product_image_storage_service.delete_blob(image_id)
        return {
            "success": True,
            "deleted_from_storage": deleted_from_storage,
            "product_id": None,
        }

    def delete_unused_blob(self, db: Session, blob_name: str | None, exclude_product_id: int | None = None) -> bool:
        if not blob_name or self._blob_used_elsewhere(db, blob_name, exclude_product_id=exclude_product_id):
            return False
        try:
            return product_image_storage_service.delete_blob(blob_name)
        except Exception:
            logger.exception("Failed to clean up unused product image blob %s", blob_name)
            return False

    def _blob_used_elsewhere(self, db: Session, blob_name: str, exclude_product_id: int | None) -> bool:
        query = db.query(Product).filter(Product.image_blob_name == blob_name)
        if exclude_product_id is not None:
            query = query.filter(Product.id != exclude_product_id)
        return query.first() is not None

    def _normalize_download_url(self, image_url: str | None) -> str:
        normalized_url = (image_url or "").strip()
        if not normalized_url:
            raise AzureBlobStorageError("Enter an image URL.", status_code=400)
        if any(char.isspace() for char in normalized_url):
            raise AzureBlobStorageError("Image URL cannot contain spaces.", status_code=400)

        parsed_url = urlparse(normalized_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise AzureBlobStorageError("Enter a valid HTTP or HTTPS image URL.", status_code=400)
        return normalized_url

    def _detect_content_type(self, file_bytes: bytes, content_type: str | None) -> str:
        normalized_content_type = (content_type or "").lower()
        if normalized_content_type == "image/jpg":
            normalized_content_type = "image/jpeg"
        if normalized_content_type in ALLOWED_MIME_TYPES:
            return normalized_content_type

        if file_bytes.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if file_bytes.startswith(b"RIFF") and file_bytes[8:12] == b"WEBP":
            return "image/webp"

        guessed = mimetypes.guess_type("downloaded-image")[0]
        if guessed in ALLOWED_MIME_TYPES:
            return guessed
        raise AzureBlobStorageError("Image URL must point to a JPG, PNG, or WEBP image.", status_code=400)

    def _image_filename_stem(self, product_name: str) -> str:
        safe = re.sub(r"[^a-z0-9]+", "-", (product_name or "product-image").lower()).strip("-")
        return safe or "product-image"


product_image_service = ProductImageService()
