from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from app.storage.base import LocalStorage, S3Storage, StorageError, check_key


async def test_local_storage(tmp_path):
    storage = LocalStorage(str(tmp_path))
    await storage.healthcheck()
    await storage.put("reports/2026/09/x.pdf", b"%PDF", "application/pdf")
    assert await storage.get("reports/2026/09/x.pdf") == b"%PDF"
    assert await storage.presigned_url("reports/2026/09/x.pdf", filename="x.pdf", ttl_seconds=60) is None
    await storage.delete("reports/2026/09/x.pdf")
    with pytest.raises(StorageError):
        await storage.get("reports/2026/09/x.pdf")


@pytest.mark.parametrize("key", ["../etc/passwd", "/abs", "a//b", "a/../b", "", "a b"])
def test_claves_no_validas(key):
    with pytest.raises(StorageError):
        check_key(key)


async def test_s3_storage_con_moto():
    with mock_aws():
        storage = S3Storage(
            bucket="rp-test",
            endpoint_url=None,
            public_endpoint_url="https://files.example.com",
            region="us-east-1",
            access_key_id="test",
            secret_access_key="test",
            create_bucket=True,
        )
        await storage.healthcheck()
        await storage.put("reports/a.pdf", b"%PDF-1.7", "application/pdf")
        assert await storage.get("reports/a.pdf") == b"%PDF-1.7"
        url = await storage.presigned_url("reports/a.pdf", filename="informe final.pdf", ttl_seconds=300)
        assert url.startswith("https://files.example.com/rp-test/reports/a.pdf?")
        assert "informe_final.pdf" in url
        obj = boto3.client("s3", region_name="us-east-1").head_object(Bucket="rp-test", Key="reports/a.pdf")
        assert obj["ContentType"] == "application/pdf"
        await storage.delete("reports/a.pdf")
        with pytest.raises(StorageError):
            await storage.get("reports/a.pdf")
