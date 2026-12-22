"""S3-compatible storage backend (AWS S3, Cloudflare R2, MinIO, Backblaze B2)."""

from __future__ import annotations

import io
import logging
import os
import posixpath
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from modelshub.storage.backends import (
    CHUNK_SIZE,
    StorageBackend,
    _verify_digest_if_given,
    sanitize_remote_path,
)

logger = logging.getLogger(__name__)


class S3StorageBackend(StorageBackend):
    """S3-compatible object storage backend implementing ``StorageBackend`` via ``boto3``."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        region_name: str = "auto",
        access_key_id: str = "",
        secret_access_key: str = "",
        prefix: str = "",
        addressing_style: str = "path",
        s3_client: Any | None = None,
    ) -> None:
        self.bucket = bucket.strip()
        if not self.bucket:
            raise ValueError("S3StorageBackend requires a non-empty bucket name.")
        self.endpoint_url = endpoint_url.strip()
        self.region_name = region_name.strip() or "auto"
        self.prefix = prefix.strip("/")
        self.base_dir = f"s3://{self.bucket}/{self.prefix}" if self.prefix else f"s3://{self.bucket}"

        if s3_client is not None:
            self._client = s3_client
        else:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                raise RuntimeError(
                    "S3StorageBackend requires boto3. Install with: pip install 'modelshub[s3]'"
                ) from exc

            cfg = Config(s3={"addressing_style": addressing_style or "path"})
            kwargs: dict[str, Any] = {"region_name": self.region_name, "config": cfg}
            if self.endpoint_url:
                kwargs["endpoint_url"] = self.endpoint_url
            if access_key_id and secret_access_key:
                kwargs["aws_access_key_id"] = access_key_id
                kwargs["aws_secret_access_key"] = secret_access_key
            self._client = boto3.client("s3", **kwargs)

    @classmethod
    def from_env(cls) -> S3StorageBackend:
        """Construct an S3StorageBackend from ``S3_*`` environment variables."""
        bucket = os.environ.get("S3_BUCKET", "").strip()
        if not bucket:
            raise RuntimeError("Missing S3 configuration: set S3_BUCKET.")
        return cls(
            bucket=bucket,
            endpoint_url=os.environ.get("S3_ENDPOINT_URL", ""),
            region_name=os.environ.get("S3_REGION", "auto"),
            access_key_id=os.environ.get("S3_ACCESS_KEY_ID", ""),
            secret_access_key=os.environ.get("S3_SECRET_ACCESS_KEY", ""),
            prefix=os.environ.get("S3_PREFIX", ""),
            addressing_style=os.environ.get("S3_ADDRESSING_STYLE", "path"),
        )

    def _key(self, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def _dir_prefix(self, remote_dir: str) -> str:
        clean = sanitize_remote_path(remote_dir) if remote_dir and remote_dir.strip("/") else ""
        if self.prefix and clean:
            return f"{self.prefix}/{clean}/"
        if self.prefix:
            return f"{self.prefix}/"
        if clean:
            return f"{clean}/"
        return ""

    def upload_file(self, local_path: str | Path, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        with open(local_path, "rb") as fp:
            self._client.upload_fileobj(fp, self.bucket, self._key(clean))
        logger.info("Uploaded '%s' to %s/%s", local_path, self.base_dir, clean)
        return clean

    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> Path:
        clean = sanitize_remote_path(remote_path)
        dest = Path(local_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with open(tmp, "wb") as fp:
                for chunk in self.stream_download(clean):
                    fp.write(chunk)
            _verify_digest_if_given(tmp, expected_sha256, remote_path)
            os.replace(tmp, dest)
            return dest
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def upload_bytes(self, data: bytes, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        self._client.put_object(Bucket=self.bucket, Key=self._key(clean), Body=data)
        return clean

    def upload_stream(self, stream: Any, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        self._client.upload_fileobj(stream, self.bucket, self._key(clean))
        return clean

    def download_bytes(self, remote_path: str) -> bytes:
        buf = io.BytesIO()
        for chunk in self.stream_download(remote_path):
            buf.write(chunk)
        return buf.getvalue()

    def stream_download(self, remote_path: str) -> Iterator[bytes]:
        key = self._key(remote_path)
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "404"):
                raise FileNotFoundError(f"S3 object not found: {key}") from exc
            raise
        body = resp["Body"]
        try:
            if hasattr(body, "iter_chunks"):
                yield from body.iter_chunks(chunk_size=CHUNK_SIZE)
            else:
                while chunk := body.read(CHUNK_SIZE):
                    yield chunk
        finally:
            if hasattr(body, "close"):
                body.close()

    def exists(self, remote_path: str) -> bool:
        return self.get_size(remote_path) is not None

    def get_size(self, remote_path: str) -> int | None:
        key = self._key(remote_path)
        try:
            resp = self._client.head_object(Bucket=self.bucket, Key=key)
            size = resp.get("ContentLength")
            return int(size) if size is not None else None
        except Exception:
            return None

    def list_files(self, remote_dir: str) -> list[str]:
        return [e["name"] for e in self.list_entries(remote_dir) if not e["is_dir"]]

    def list_entries(self, remote_dir: str) -> list[dict[str, Any]]:
        prefix = self._dir_prefix(remote_dir)
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        token: str | None = None

        while True:
            kwargs: dict[str, Any] = {
                "Bucket": self.bucket,
                "Prefix": prefix,
                "Delimiter": "/",
            }
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._client.list_objects_v2(**kwargs)

            for cp in resp.get("CommonPrefixes", []) or []:
                raw_p = str(cp.get("Prefix", "")).rstrip("/")
                name = posixpath.basename(raw_p)
                if name and name not in seen:
                    seen.add(name)
                    results.append({"name": name, "is_dir": True, "size": None})

            for obj in resp.get("Contents", []) or []:
                key = str(obj.get("Key", ""))
                if key == prefix or key.endswith("/"):
                    continue
                name = posixpath.basename(key)
                if name and name not in seen:
                    seen.add(name)
                    sz = obj.get("Size")
                    results.append(
                        {"name": name, "is_dir": False, "size": int(sz) if sz is not None else None}
                    )

            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")

        results.sort(key=lambda item: item["name"])
        return results

    def delete_file(self, remote_path: str) -> bool:
        if not self.exists(remote_path):
            return False
        self._client.delete_object(Bucket=self.bucket, Key=self._key(remote_path))
        return True

    def delete_recursive(self, remote_path: str) -> bool:
        exact_key = self._key(remote_path)
        prefix = f"{exact_key}/"
        keys_to_delete: list[str] = []

        if self.exists(remote_path):
            keys_to_delete.append(exact_key)

        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._client.list_objects_v2(**kwargs)
            for obj in resp.get("Contents", []) or []:
                if obj.get("Key"):
                    keys_to_delete.append(str(obj["Key"]))
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")

        if not keys_to_delete:
            return False

        for i in range(0, len(keys_to_delete), 1000):
            batch = [{"Key": k} for k in keys_to_delete[i : i + 1000]]
            self._client.delete_objects(Bucket=self.bucket, Delete={"Objects": batch})
        return True

    def list_root_entries(self) -> list[str]:
        return [e["name"] for e in self.list_entries("")]
