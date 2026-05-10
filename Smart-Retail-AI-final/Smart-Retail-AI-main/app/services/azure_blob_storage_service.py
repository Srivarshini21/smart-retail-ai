from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import mimetypes
from dataclasses import dataclass
from datetime import datetime
from email.utils import formatdate
from pathlib import PurePath
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from app.config import settings


logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
AZURE_STORAGE_VERSION = "2023-11-03"


class AzureBlobStorageError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class UploadedBlob:
    url: str
    blob_name: str
    content_type: str
    size: int
    sha256: str
    duplicate: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "blob_name": self.blob_name,
            "content_type": self.content_type,
            "size": self.size,
            "sha256": self.sha256,
            "duplicate": self.duplicate,
        }


class AzureBlobStorageService:
    """Small Azure Blob Storage REST client for product images."""

    def __init__(self):
        self.container_name = settings.azure_storage_container or "product-images"

    def upload_product_image(
        self,
        file_bytes: bytes,
        filename: str,
        content_type: str | None,
    ) -> UploadedBlob:
        self._ensure_configured()
        clean_name = self._safe_filename(filename)
        extension = self._extension(clean_name)
        detected_content_type = self._validate_image(file_bytes, extension, content_type)
        sha256 = hashlib.sha256(file_bytes).hexdigest()
        blob_name = f"product-image-{sha256[:32]}.{extension}"
        public_url = self.get_public_url(blob_name)

        self._ensure_container()
        if self._blob_exists(blob_name):
            logger.info("Skipping duplicate Azure Blob upload for %s", blob_name)
            return UploadedBlob(
                url=public_url,
                blob_name=blob_name,
                content_type=detected_content_type,
                size=len(file_bytes),
                sha256=sha256,
                duplicate=True,
            )

        headers = {
            "Content-Type": detected_content_type,
            "Content-Length": str(len(file_bytes)),
            "x-ms-blob-type": "BlockBlob",
            "x-ms-meta-source": "product-image",
            "x-ms-meta-sha256": sha256,
            "x-ms-meta-original-name": quote(clean_name)[:256],
        }
        self._send_request("PUT", blob_name=blob_name, data=file_bytes, headers=headers)
        logger.info("Uploaded product image to Azure Blob Storage: %s", blob_name)
        return UploadedBlob(
            url=public_url,
            blob_name=blob_name,
            content_type=detected_content_type,
            size=len(file_bytes),
            sha256=sha256,
        )

    def delete_blob(self, blob_name: str) -> bool:
        self._ensure_configured()
        clean_blob_name = self._safe_blob_name(blob_name)
        try:
            self._send_request("DELETE", blob_name=clean_blob_name)
            logger.info("Deleted Azure Blob image: %s", clean_blob_name)
            return True
        except AzureBlobStorageError as exc:
            if exc.status_code == 404:
                logger.info("Azure Blob image already missing: %s", clean_blob_name)
                return False
            raise

    def get_public_url(self, blob_name: str) -> str:
        account = self._connection_info()["account_name"]
        blob_endpoint = self._connection_info().get("blob_endpoint")
        endpoint = blob_endpoint.rstrip("/") if blob_endpoint else f"https://{account}.blob.core.windows.net"
        return f"{endpoint}/{quote(self.container_name)}/{quote(blob_name)}"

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

    def _ensure_container(self) -> None:
        try:
            self._send_request(
                "PUT",
                query={"restype": "container"},
                headers={"Content-Length": "0", "x-ms-blob-public-access": "blob"},
            )
        except AzureBlobStorageError as exc:
            if exc.status_code != 409:
                raise

    def _blob_exists(self, blob_name: str) -> bool:
        try:
            self._send_request("HEAD", blob_name=blob_name)
            return True
        except AzureBlobStorageError as exc:
            if exc.status_code == 404:
                return False
            raise

    def _send_request(
        self,
        method: str,
        blob_name: str | None = None,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> bytes:
        info = self._connection_info()
        url = self._build_url(blob_name, query)
        request_headers = dict(headers or {})
        request_headers.setdefault("x-ms-date", formatdate(usegmt=True))
        request_headers.setdefault("x-ms-version", AZURE_STORAGE_VERSION)
        if data is not None:
            request_headers.setdefault("Content-Length", str(len(data)))
        elif method in {"PUT", "POST"}:
            request_headers.setdefault("Content-Length", "0")

        sas_token = info.get("shared_access_signature")
        if info.get("account_key"):
            request_headers["Authorization"] = self._authorization_header(
                method=method,
                url=url,
                headers=request_headers,
                account_name=info["account_name"],
                account_key=info["account_key"],
            )
        elif sas_token:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{sas_token.lstrip('?')}"
        else:
            raise AzureBlobStorageError("Azure Storage connection string must include AccountKey or SAS.", status_code=500)

        request = Request(url=url, data=data, headers=request_headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:500]
            logger.warning("Azure Blob request failed: %s %s %s", method, exc.code, detail)
            raise AzureBlobStorageError("Azure Blob Storage request failed.", status_code=exc.code) from exc
        except URLError as exc:
            logger.exception("Azure Blob Storage is unreachable")
            raise AzureBlobStorageError("Azure Blob Storage is unreachable.", status_code=502) from exc

    def _authorization_header(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        account_name: str,
        account_key: str,
    ) -> str:
        parsed = urlparse(url)
        canonicalized_headers = self._canonicalized_headers(headers)
        canonicalized_resource = self._canonicalized_resource(account_name, parsed)
        content_length = headers.get("Content-Length", "")
        if content_length == "0":
            content_length = ""
        string_to_sign = "\n".join(
            [
                method.upper(),
                headers.get("Content-Encoding", ""),
                headers.get("Content-Language", ""),
                content_length,
                headers.get("Content-MD5", ""),
                headers.get("Content-Type", ""),
                "",
                headers.get("If-Modified-Since", ""),
                headers.get("If-Match", ""),
                headers.get("If-None-Match", ""),
                headers.get("If-Unmodified-Since", ""),
                headers.get("Range", ""),
                canonicalized_headers,
                canonicalized_resource,
            ]
        )
        decoded_key = base64.b64decode(account_key)
        signature = base64.b64encode(
            hmac.new(decoded_key, string_to_sign.encode("utf-8"), hashlib.sha256).digest()
        ).decode("utf-8")
        return f"SharedKey {account_name}:{signature}"

    def _canonicalized_headers(self, headers: dict[str, str]) -> str:
        x_ms_headers = []
        for key, value in headers.items():
            lower_key = key.lower()
            if lower_key.startswith("x-ms-"):
                normalized_value = " ".join(str(value).split())
                x_ms_headers.append((lower_key, normalized_value))
        return "\n".join(f"{key}:{value}" for key, value in sorted(x_ms_headers))

    def _canonicalized_resource(self, account_name: str, parsed_url) -> str:
        path = parsed_url.path or "/"
        canonicalized = f"/{account_name}{path}"
        if not parsed_url.query:
            return canonicalized

        query_parts: dict[str, list[str]] = {}
        for part in parsed_url.query.split("&"):
            if not part:
                continue
            key, _, value = part.partition("=")
            query_parts.setdefault(key.lower(), []).append(value)

        for key in sorted(query_parts):
            canonicalized += f"\n{key}:{','.join(sorted(query_parts[key]))}"
        return canonicalized

    def _build_url(self, blob_name: str | None, query: dict[str, str] | None) -> str:
        info = self._connection_info()
        account = info["account_name"]
        blob_endpoint = info.get("blob_endpoint")
        endpoint = blob_endpoint.rstrip("/") if blob_endpoint else f"https://{account}.blob.core.windows.net"
        path = f"{endpoint}/{quote(self.container_name)}"
        if blob_name:
            path = f"{path}/{quote(blob_name)}"
        if query:
            return f"{path}?{urlencode(query)}"
        return path

    def _connection_info(self) -> dict[str, str]:
        connection_string = settings.azure_storage_connection_string or ""
        parts = {}
        for segment in connection_string.split(";"):
            if not segment or "=" not in segment:
                continue
            key, value = segment.split("=", 1)
            parts[key.strip().lower()] = value.strip()

        if parts.get("usedevelopmentstorage", "").lower() == "true":
            raise AzureBlobStorageError("Use a real Azure Storage connection string for product uploads.", status_code=500)

        account_name = parts.get("accountname")
        if not account_name:
            raise AzureBlobStorageError("Azure Storage connection string is not configured.", status_code=500)

        protocol = parts.get("defaultendpointsprotocol", "https")
        suffix = parts.get("endpointsuffix", "core.windows.net")
        blob_endpoint = parts.get("blobendpoint") or f"{protocol}://{account_name}.blob.{suffix}"
        return {
            "account_name": account_name,
            "account_key": parts.get("accountkey", ""),
            "shared_access_signature": parts.get("sharedaccesssignature", ""),
            "blob_endpoint": blob_endpoint,
        }

    def _ensure_configured(self) -> None:
        if not settings.azure_storage_connection_string:
            raise AzureBlobStorageError("Azure Storage connection string is not configured.", status_code=500)
        if not self.container_name:
            raise AzureBlobStorageError("Azure Storage container is not configured.", status_code=500)

    def _safe_filename(self, filename: str) -> str:
        name = PurePath(filename or "product-image").name
        safe = "".join(char if char.isalnum() or char in {".", "-", "_"} else "-" for char in name)
        return safe.strip(".-_") or f"product-image-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"

    def _extension(self, filename: str) -> str:
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if extension == "jpg":
            return "jpeg"
        return extension

    def _safe_blob_name(self, blob_name: str) -> str:
        clean = PurePath(blob_name or "").name
        if not clean or clean in {".", ".."}:
            raise AzureBlobStorageError("Invalid image reference.", status_code=400)
        return clean


azure_blob_storage_service = AzureBlobStorageService()
