"""Almacenamiento de artefactos: S3-compatible (RustFS/MinIO/S3/R2...) o disco local."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any, Protocol

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,500}$")


class StorageError(RuntimeError):
    pass


def check_key(key: str) -> str:
    if not _SAFE_KEY_RE.match(key) or ".." in key or "//" in key:
        raise StorageError(f"Clave de objeto no válida: {key!r}")
    return key


class ArtifactStorage(Protocol):
    kind: str

    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...

    async def presigned_url(self, key: str, *, filename: str, ttl_seconds: int) -> str | None: ...

    async def healthcheck(self) -> None: ...


class LocalStorage:
    kind = "local"

    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / check_key(key)).resolve()
        if os.path.commonpath([path, self.root]) != str(self.root):
            raise StorageError("Ruta fuera del almacenamiento")
        return path

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(_write)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise StorageError(f"No existe el objeto {key}") from exc

    async def delete(self, key: str) -> None:
        path = self._path(key)
        await asyncio.to_thread(lambda: path.unlink(missing_ok=True))

    async def presigned_url(self, key: str, *, filename: str, ttl_seconds: int) -> str | None:
        return None  # la API sirve el fichero directamente

    async def healthcheck(self) -> None:
        await asyncio.to_thread(lambda: self.root.mkdir(parents=True, exist_ok=True))


class S3Storage:
    kind = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        public_endpoint_url: str | None,
        region: str,
        access_key_id: str | None,
        secret_access_key: str | None,
        create_bucket: bool = False,
    ) -> None:
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self._create_bucket = create_bucket
        self._bucket_ready = False
        common: dict[str, Any] = {
            "region_name": region,
            "aws_access_key_id": access_key_id,
            "aws_secret_access_key": secret_access_key,
            "config": Config(
                signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3}
            ),
        }
        self._client = boto3.client("s3", endpoint_url=endpoint_url, **common)
        # Las URLs firmadas incluyen el host en la firma: se generan con el endpoint público.
        self._presign_client = (
            boto3.client("s3", endpoint_url=public_endpoint_url, **common)
            if public_endpoint_url and public_endpoint_url != endpoint_url
            else self._client
        )

    async def _ensure_bucket(self) -> None:
        if self._bucket_ready or not self._create_bucket:
            return
        from botocore.exceptions import ClientError

        def _create() -> None:
            try:
                self._client.head_bucket(Bucket=self.bucket)
            except ClientError:
                self._client.create_bucket(Bucket=self.bucket)

        await asyncio.to_thread(_create)
        self._bucket_ready = True

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self._ensure_bucket()
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self.bucket,
            Key=check_key(key),
            Body=data,
            ContentType=content_type,
        )

    async def get(self, key: str) -> bytes:
        from botocore.exceptions import ClientError

        try:
            obj = await asyncio.to_thread(self._client.get_object, Bucket=self.bucket, Key=check_key(key))
        except ClientError as exc:
            raise StorageError(f"No existe el objeto {key}") from exc
        body: bytes = await asyncio.to_thread(obj["Body"].read)
        return body

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self.bucket, Key=check_key(key))

    async def presigned_url(self, key: str, *, filename: str, ttl_seconds: int) -> str | None:
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
        url: str = await asyncio.to_thread(
            self._presign_client.generate_presigned_url,
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": check_key(key),
                "ResponseContentDisposition": f'attachment; filename="{safe_name}"',
            },
            ExpiresIn=ttl_seconds,
        )
        return url

    async def healthcheck(self) -> None:
        await self._ensure_bucket()
        await asyncio.to_thread(self._client.head_bucket, Bucket=self.bucket)
