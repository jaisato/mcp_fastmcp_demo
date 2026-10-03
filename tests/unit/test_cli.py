"""CLI de administración (typer)."""

from __future__ import annotations

import asyncio

import pytest
from typer.testing import CliRunner

from app import cli
from app.config import get_settings
from app.context import build_context
from app.db.models import Base
from tests.support import FULL


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    db = f"sqlite+aiosqlite:///{tmp_path}/cli.db"
    monkeypatch.setenv("DATABASE_URL", db)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    async def create_tables() -> None:
        ctx = build_context(get_settings())
        async with ctx.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await ctx.aclose()

    asyncio.run(create_tables())
    yield tmp_path
    get_settings.cache_clear()


def test_seed_y_api_keys(cli_env):
    runner = CliRunner()
    seeded = runner.invoke(cli.app, ["seed-dev"])
    assert seeded.exit_code == 0, seeded.output
    assert "API key (admin): rp_" in seeded.output
    again = runner.invoke(cli.app, ["seed-dev"])
    assert "ya existe" in again.output
    user = runner.invoke(cli.app, ["create-user", "--email", "ed@example.com", "--role", "editor"],
                         input="clave-larga-123\nclave-larga-123\n")  # fmt: skip
    assert user.exit_code == 0, user.output
    key = runner.invoke(cli.app, ["create-api-key", "--email", "ed@example.com", "--scopes", "read,mcp"])
    assert key.output.strip().startswith("rp_")
    missing = runner.invoke(cli.app, ["create-api-key", "--email", "nadie@example.com"])
    assert missing.exit_code != 0
    admin = runner.invoke(
        cli.app, ["create-admin", "--email", "root@example.com"], input="clave-larga-123\nclave-larga-123\n"
    )
    assert "Administrador creado" in admin.output


def test_run_report_guarda_ficheros(cli_env, fake_github):
    out = cli_env / "salida"
    result = CliRunner().invoke(
        cli.app, ["run-report", "repo_health", "--repo", FULL, "--formats", "markdown", "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    files = list(out.iterdir())
    assert len(files) == 1 and files[0].suffix == ".md"
    notes = CliRunner().invoke(
        cli.app, ["run-report", "release_notes", "--repo", FULL, "--head", "v1.1.0", "--formats", "markdown"]
    )
    assert notes.exit_code == 0, notes.output
    weekly = CliRunner().invoke(
        cli.app, ["run-report", "weekly_activity", "--repo", FULL, "--formats", "markdown"]
    )
    assert weekly.exit_code == 0, weekly.output
    failed = CliRunner().invoke(
        cli.app, ["run-report", "repo_health", "--repo", "octo/nope", "--formats", "markdown"]
    )
    assert failed.exit_code == 1


def test_deliver_sin_canales(cli_env, fake_github):
    import uuid

    result = CliRunner().invoke(cli.app, ["deliver", str(uuid.uuid4())])
    assert result.exit_code != 0  # la ejecución no existe


def test_seed_deshabilitado_en_produccion(cli_env, monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    get_settings.cache_clear()
    result = CliRunner().invoke(cli.app, ["seed-dev"])
    assert result.exit_code != 0
