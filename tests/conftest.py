"""Fixtures comunes.

Los tests unitarios no necesitan servicios externos: SQLite (aiosqlite), almacenamiento
local, broker en memoria, LLM ``fake`` y GitHub simulado con respx.
"""

from __future__ import annotations

import os
import tempfile

from tests import _env  # noqa: F401  (captura el entorno real antes de sobrescribirlo)

# Debe fijarse antes de importar la app (el broker y get_settings() leen el entorno al importar).
_DATA = tempfile.mkdtemp(prefix="repopulse-tests-")
for key, value in {
    "APP_ENV": "test",
    "REDIS_URL": "",
    "JOBS_BACKEND": "inmemory",
    "STORAGE_BACKEND": "local",
    "DATA_DIR": _DATA,
    "LLM_PROVIDER": "fake",
    "GITHUB_API_URL": "https://api.github.test",
    "GITHUB_TOKEN": "",
    "LEGACY_PUBLIC": "false",
    "DATABASE_URL": f"sqlite+aiosqlite:///{_DATA}/default.db",
    "SMTP_HOST": "",
}.items():
    os.environ[key] = value

import asyncio  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from datetime import UTC, datetime  # noqa: E402
from pathlib import Path  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
import respx  # noqa: E402

from app.config import Settings, get_settings  # noqa: E402
from app.context import AppContext, build_context, set_context  # noqa: E402
from app.db.models import Base  # noqa: E402
from app.jobs import liveness  # noqa: E402
from app.llm.providers import FakeProvider  # noqa: E402
from app.storage.base import LocalStorage  # noqa: E402
from tests.support import FakeGitHub, make_github  # noqa: E402


@pytest.fixture(autouse=True)
def alive(tmp_path, monkeypatch) -> Path:
    """El latido de worker y scheduler va al directorio del test, no al /tmp de la máquina."""
    path = tmp_path / "alive"
    monkeypatch.setattr(liveness, "ALIVE_FILE", path)
    return path


@pytest.fixture
def settings(tmp_path) -> Settings:
    get_settings.cache_clear()
    return get_settings().model_copy(
        update={
            "database_url": f"sqlite+aiosqlite:///{tmp_path}/test.db",
            "data_dir": str(tmp_path),
            "webhook_allow_private": True,
            "max_wait_seconds": 10,
        }
    )


@pytest.fixture
def fake_github() -> Iterator[FakeGitHub]:
    fake = FakeGitHub()
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.route(host="api.github.test").mock(side_effect=fake.handler)
        router.route(host="uploads.github.test").mock(side_effect=fake.handler)
        router.route(host="127.0.0.1").pass_through()
        fake.router = router
        yield fake


@pytest.fixture
async def ctx(settings, tmp_path) -> AsyncIterator[AppContext]:
    context = build_context(
        settings,
        storage=LocalStorage(str(tmp_path / "artifacts")),
        llm=FakeProvider(),
        github=make_github(),
    )
    async with context.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    set_context(context)
    from app.jobs.broker import broker

    await broker.startup()
    try:
        yield context
    finally:
        await broker.shutdown()
        set_context(None)
        await context.aclose()


@dataclass
class Tokens:
    admin: str
    editor: str
    viewer: str
    mcp_only: str


@pytest.fixture
async def tokens(ctx) -> Tokens:
    from app.services import users

    async with ctx.sessionmaker() as session:
        admin = await users.create_user(
            session, email="admin@example.com", password="admin-password-1", role="admin"
        )
        editor = await users.create_user(
            session, email="editor@example.com", password="editor-password-1", role="editor"
        )
        viewer = await users.create_user(
            session, email="viewer@example.com", password="viewer-password-1", role="viewer"
        )
        _, a = await users.create_api_key(session, user=admin, name="admin", scopes=["admin"])
        _, e = await users.create_api_key(
            session, user=editor, name="editor", scopes=["read", "write", "mcp"]
        )
        _, v = await users.create_api_key(session, user=viewer, name="viewer", scopes=["read"])
        _, m = await users.create_api_key(session, user=editor, name="solo-read", scopes=["read"])
        await session.commit()
    return Tokens(admin=a.token, editor=e.token, viewer=v.token, mcp_only=m.token)


@asynccontextmanager
async def run_lifespan(application) -> AsyncIterator[None]:
    """Entra y sale del lifespan en la misma tarea (los task groups de anyio lo exigen)."""
    started, stop = asyncio.Event(), asyncio.Event()
    errors: list[BaseException] = []

    async def runner() -> None:
        try:
            async with application.router.lifespan_context(application):
                started.set()
                await stop.wait()
        except BaseException as exc:  # pragma: no cover - solo si el arranque falla
            errors.append(exc)
            started.set()

    task = asyncio.create_task(runner())
    await started.wait()
    if errors:
        raise errors[0]
    try:
        yield
    finally:
        stop.set()
        await task


@pytest.fixture
async def app(ctx, settings):
    from app.main import create_app

    application = create_app(settings=settings, context=ctx)
    async with run_lifespan(application):
        yield application


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


@pytest.fixture
def now() -> datetime:
    return datetime.now(UTC)
