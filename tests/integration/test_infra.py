"""Integración con Postgres, Redis/Valkey y S3 (RustFS) reales.

Variables (CI las define; ``make test-integration`` también):
  TEST_DATABASE_URL, TEST_REDIS_URL, TEST_S3_ENDPOINT_URL, TEST_S3_ACCESS_KEY_ID, TEST_S3_SECRET_ACCESS_KEY
Se usa una base de datos dedicada (``<db>_it``) para no tocar los datos de desarrollo.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.auth.ratelimit import RedisRateLimiter
from app.auth.security import SYSTEM_PRINCIPAL
from app.config import get_settings
from app.context import build_context, set_context
from app.jobs import broker as broker_module
from app.jobs import scheduler
from app.llm.providers import FakeProvider
from app.services import reports as report_service
from tests._env import ORIGINAL
from tests.support import FULL

pytestmark = pytest.mark.integration

DB_URL = ORIGINAL.get("TEST_DATABASE_URL")
REDIS_URL = ORIGINAL.get("TEST_REDIS_URL")
S3_URL = ORIGINAL.get("TEST_S3_ENDPOINT_URL")

if not (DB_URL and REDIS_URL and S3_URL):
    pytest.skip("Define TEST_DATABASE_URL, TEST_REDIS_URL y TEST_S3_ENDPOINT_URL", allow_module_level=True)


def _with_db(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


BASE_DB = urlsplit(DB_URL).path.lstrip("/") or "repopulse"
IT_DB = f"{BASE_DB}_it"
IT_URL = _with_db(DB_URL, IT_DB)


async def _recreate_database() -> None:
    admin = create_async_engine(_with_db(DB_URL, "postgres"), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{IT_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{IT_DB}"'))
    await admin.dispose()


def _alembic(*args: str) -> None:
    env = {**os.environ, "DATABASE_URL": IT_URL}
    subprocess.run([sys.executable, "-m", "alembic", *args], check=True, env=env)


@pytest.fixture(scope="module")
def migrated_db():
    asyncio.run(_recreate_database())
    _alembic("upgrade", "head")
    return IT_URL


def test_migraciones_suben_y_bajan(migrated_db):
    async def tables() -> set[str]:
        engine = create_async_engine(migrated_db)
        async with engine.connect() as conn:
            names = await conn.run_sync(lambda sync: set(inspect(sync).get_table_names()))
        await engine.dispose()
        return names

    expected = {
        "users",
        "api_keys",
        "repositories",
        "schedules",
        "report_runs",
        "report_artifacts",
        "deliveries",
    }
    assert expected <= asyncio.run(tables())
    _alembic("downgrade", "base")
    assert asyncio.run(tables()) <= {"alembic_version"}
    _alembic("upgrade", "head")
    assert expected <= asyncio.run(tables())


@pytest.fixture
async def real_ctx(migrated_db, tmp_path):
    settings = get_settings().model_copy(
        update={
            "database_url": migrated_db,
            "redis_url": REDIS_URL,
            "storage_backend": "s3",
            "s3_endpoint_url": S3_URL,
            "s3_public_endpoint_url": S3_URL,
            "s3_bucket": ORIGINAL.get("TEST_S3_BUCKET", "repopulse-it"),
            "s3_access_key_id": SecretStr(ORIGINAL.get("TEST_S3_ACCESS_KEY_ID", "repopulse")),
            "s3_secret_access_key": SecretStr(
                ORIGINAL.get("TEST_S3_SECRET_ACCESS_KEY", "repopulse-dev-secret")
            ),
            "s3_create_bucket": True,
            "data_dir": str(tmp_path),
        }
    )
    ctx = build_context(settings, llm=FakeProvider())  # GitHubClient con caché ETag en Redis
    set_context(ctx)
    try:
        yield ctx
    finally:
        set_context(None)
        await ctx.aclose()


async def test_informe_completo_con_servicios_reales(real_ctx, fake_github):
    s3_host = urlsplit(S3_URL).hostname
    fake_github.router.route(host=s3_host).pass_through()
    await real_ctx.redis.flushdb()
    async with real_ctx.sessionmaker() as session:
        run, _ = await report_service.create_run(
            real_ctx, session, kind="weekly_activity", params={"repositories": [FULL]},
            formats=["pdf", "markdown"], principal=SYSTEM_PRINCIPAL, enqueue=False,
        )  # fmt: skip
    done = await report_service.execute_run(real_ctx, run.id)
    assert done.status == "succeeded", done.error
    assert done.report_data["kind"] == "weekly_activity"

    url = await report_service.artifact_download_url(real_ctx, done, "pdf")
    async with httpx.AsyncClient() as client:
        pdf = await client.get(url)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    assert await real_ctx.redis.keys("gh:etag:*"), "las respuestas de GitHub deberían estar cacheadas"
    assert await real_ctx.redis.keys("llm:summary:*")
    assert await real_ctx.budget.remaining() < real_ctx.settings.llm_daily_token_budget
    assert (await real_ctx.storage.get(done.artifacts[0].object_key))[:4] in (b"%PDF", b"# Ac")

    limiter = RedisRateLimiter(real_ctx.redis, per_minute=2)
    results = [(await limiter.hit("it")).allowed for _ in range(3)]
    assert results == [True, True, False]
    await real_ctx.storage.healthcheck()


async def test_lock_del_scheduler_es_exclusivo(real_ctx):
    async with real_ctx.engine.connect() as first, real_ctx.engine.connect() as second:
        assert await scheduler._try_lock(first)
        assert not await scheduler._try_lock(second)
        await first.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": scheduler.LOCK_ID})
        assert await scheduler._try_lock(second)
        await second.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": scheduler.LOCK_ID})


async def test_tick_con_skip_locked(real_ctx):
    from datetime import UTC, datetime, timedelta

    from app.services import schedules

    enqueued = []

    async def capture(run_id):
        enqueued.append(run_id)

    real_ctx.enqueue = capture
    async with real_ctx.sessionmaker() as session:
        schedule = await schedules.create_schedule(
            session, real_ctx.secret_box, name="IT", kind="repo_health", params={"repository": FULL},
            cron="0 * * * *", actor="it",
        )  # fmt: skip
        schedule.next_run_at = datetime.now(UTC) - timedelta(minutes=5)
        await session.commit()
    first, second = await asyncio.gather(scheduler.tick(real_ctx), scheduler.tick(real_ctx))
    assert len(first) + len(second) == 1  # FOR UPDATE SKIP LOCKED evita duplicados
    assert len(enqueued) == 1


async def test_el_worker_espera_trabajo_mas_de_cinco_segundos_sin_morir(monkeypatch):
    # redis-py 8 corta cualquier lectura a los 5 s; el BRPOP del worker con la cola vacía moría ahí
    # (redis.exceptions.TimeoutError) y se llevaba por delante la tarea en marcha.
    settings = get_settings().model_copy(update={"jobs_backend": "redis", "redis_url": REDIS_URL})
    monkeypatch.setattr(broker_module, "get_settings", lambda: settings)
    queue = broker_module._make_broker()
    queue.queue_name = f"it:{uuid.uuid4()}"
    waiting = queue.listen()
    try:
        with pytest.raises(asyncio.TimeoutError):  # sigue esperando: el plazo que vence es el del test
            await asyncio.wait_for(anext(waiting), timeout=6.5)
    finally:
        await waiting.aclose()
        await queue.shutdown()
