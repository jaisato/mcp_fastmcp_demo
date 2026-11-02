"""Panel web: login, CSRF, roles, informes, repositorios, programaciones y API keys."""

from __future__ import annotations

import re
import types

import httpx
import pytest

from tests.support import FULL


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "no hay token CSRF en la página"
    return match.group(1)


async def _login(client: httpx.AsyncClient, email: str, password: str) -> str:
    page = await client.get("/login")
    resp = await client.post(
        "/login", data={"email": email, "password": password, "csrf_token": _csrf(page.text)}
    )
    assert resp.status_code == 303, resp.text
    home = await client.get("/")
    assert home.status_code == 200
    return _csrf(home.text)


@pytest.fixture
async def editor(client, tokens):
    return await _login(client, "editor@example.com", "editor-password-1")


async def test_sin_sesion_redirige_a_login(client):
    resp = await client.get("/reports")
    assert resp.status_code == 303 and resp.headers["location"] == "/login"
    htmx = await client.get("/reports", headers={"HX-Request": "true"})
    assert htmx.status_code == 401 and htmx.headers["hx-redirect"] == "/login"


async def test_login_incorrecto_y_csrf(client, tokens):
    page = await client.get("/login")
    assert "Content-Security-Policy" in page.headers and page.headers["x-frame-options"] == "DENY"
    bad = await client.post(
        "/login", data={"email": "editor@example.com", "password": "mal", "csrf_token": _csrf(page.text)}
    )
    assert "Credenciales incorrectas" in bad.text
    no_csrf = await client.post(
        "/login", data={"email": "editor@example.com", "password": "editor-password-1"}
    )
    assert no_csrf.status_code == 403


async def test_limite_de_intentos_de_login(client, tokens, monkeypatch):
    # El limitador cuenta por minuto de reloj (`int(time.time() // 60)`): si los once
    # intentos cruzaran un cambio de minuto, el contador se reiniciaría y el test
    # fallaría de forma intermitente (pasó en CI el 17-10). Reloj fijo durante el test.
    import app.auth.ratelimit as ratelimit

    monkeypatch.setattr(ratelimit, "time", types.SimpleNamespace(time=lambda: 1_000_000.0))
    page = await client.get("/login")
    token = _csrf(page.text)
    for _ in range(10):
        await client.post("/login", data={"email": "x@example.com", "password": "y", "csrf_token": token})
    blocked = await client.post(
        "/login", data={"email": "x@example.com", "password": "y", "csrf_token": token}
    )
    assert "Demasiados intentos" in blocked.text


async def test_flujo_de_informe_desde_el_panel(client, editor, fake_github):
    form = await client.get("/reports/new")
    assert "Nuevo informe" in form.text
    resp = await client.post(
        "/reports/new",
        data={
            "csrf_token": editor,
            "kind": "repo_health",
            "repositories": FULL,
            "formats": ["markdown", "pdf"],
        },
    )
    assert resp.status_code == 303
    detail = await client.get(resp.headers["location"])
    assert "Resumen ejecutivo" in detail.text
    run_id = resp.headers["location"].rsplit("/", 1)[1]
    status = await client.get(f"/reports/{run_id}/status")
    assert status.headers.get("hx-refresh") == "true"
    row = await client.get(f"/reports/{run_id}/row")
    assert "succeeded" in row.text
    listing = await client.get("/reports?kind=repo_health&status=succeeded&page=1")
    assert run_id in listing.text
    dashboard = await client.get("/")
    assert run_id in dashboard.text
    pdf = await client.get(f"/api/v1/reports/{run_id}/artifacts/pdf")  # la cookie vale para lecturas
    assert pdf.status_code == 200
    denied = await client.post("/api/v1/reports/repo-health", json={"repository": FULL})
    assert denied.status_code == 401  # pero no para escrituras (CSRF)
    assert (await client.get(f"/reports/{'0' * 8}-0000-0000-0000-{'0' * 12}")).status_code == 404


async def test_informe_con_errores_de_formulario(client, editor):
    bad = await client.post(
        "/reports/new", data={"csrf_token": editor, "kind": "repo_health", "repositories": ""}
    )
    assert "Indica un repositorio" in bad.text
    bad_kind = await client.post(
        "/reports/new", data={"csrf_token": editor, "kind": "x", "repositories": FULL}
    )
    assert "Tipo de informe no válido" in bad_kind.text


async def test_repositorios_desde_el_panel(client, editor, fake_github):
    await client.post("/repos", data={"csrf_token": editor, "full_name": FULL, "llm_allowed": "on"})
    page = await client.get("/repos")
    assert "octo/demo" in page.text and "Permitido" in page.text
    repo_id = re.search(r"/repos/([0-9a-f-]{36})/llm", page.text).group(1)
    await client.post(f"/repos/{repo_id}/llm", data={"csrf_token": editor, "llm_allowed": "false"})
    assert "Bloqueado" in (await client.get("/repos")).text
    await client.post("/repos", data={"csrf_token": editor, "full_name": "octo/nope"})
    assert "No encontrado" in (await client.get("/repos")).text
    await client.post(f"/repos/{repo_id}/delete", data={"csrf_token": editor})
    assert "No hay repositorios" in (await client.get("/repos")).text


async def test_programaciones_desde_el_panel(client, editor, fake_github):
    preview = await client.get(
        "/schedules/preview", params={"cron": "0 8 * * 1", "timezone": "Europe/Madrid"}
    )
    assert "Próximas" in preview.text
    bad_preview = await client.get("/schedules/preview", params={"cron": "x"})
    assert "no válida" in bad_preview.text
    impossible = await client.get("/schedules/preview", params={"cron": "0 0 31 2 *"})
    assert impossible.status_code == 200
    assert "ninguna fecha posible" in impossible.text
    resp = await client.post(
        "/schedules",
        data={
            "csrf_token": editor, "name": "Semanal", "kind": "weekly_activity", "repositories": FULL,
            "cron": "0 8 * * 1", "timezone": "Europe/Madrid", "formats": "pdf",
            "webhook_url": "https://hooks.example.test/x", "slack_webhook_url": "https://hooks.slack.com/services/a",
            "email_to": "a@example.com", "gh_issue_repo": FULL, "gh_issue_number": "3",
        },
    )  # fmt: skip
    assert resp.status_code == 303
    page = await client.get("/schedules")
    assert "Semanal" in page.text and "webhook → hooks.example.test" in page.text
    sid = re.search(r"/schedules/([0-9a-f-]{36})/toggle", page.text).group(1)
    await client.post(f"/schedules/{sid}/toggle", data={"csrf_token": editor})
    assert "pausada" in (await client.get("/schedules")).text
    fake_github.router.post("https://hooks.example.test/x").respond(200)
    fake_github.router.post("https://hooks.slack.com/services/a").respond(200)
    run = await client.post(f"/schedules/{sid}/run", data={"csrf_token": editor})
    assert run.headers["location"].startswith("/reports/")
    await client.post(f"/schedules/{sid}/delete", data={"csrf_token": editor})
    assert "No hay programaciones" in (await client.get("/schedules")).text
    invalid = await client.post(
        "/schedules",
        data={
            "csrf_token": editor,
            "name": "x",
            "kind": "repo_health",
            "repositories": FULL,
            "cron": "* * * * *",
        },
    )
    assert "15 minutos" in invalid.text


async def test_api_keys_desde_el_panel(client, editor):
    page = await client.get("/settings/api-keys")
    assert "Nueva API key" in page.text
    created = await client.post(
        "/settings/api-keys", data={"csrf_token": editor, "name": "vscode", "scopes": ["read", "mcp"]}
    )
    assert "Copia tu API key" in created.text
    token = re.search(r"(rp_[0-9a-f]{8}_[A-Za-z0-9_-]+)", created.text).group(1)
    me = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["scopes"] == ["mcp", "read"]
    too_much = await client.post(
        "/settings/api-keys", data={"csrf_token": editor, "name": "x", "scopes": ["admin"]}
    )
    assert "no permite" in too_much.text
    key_id = re.search(r"/settings/api-keys/([0-9a-f-]{36})/revoke", created.text).group(1)
    await client.post(f"/settings/api-keys/{key_id}/revoke", data={"csrf_token": editor})
    assert "revocada" in (await client.get("/settings/api-keys")).text


async def test_viewer_solo_lectura(client, tokens):
    csrf = await _login(client, "viewer@example.com", "viewer-password-1")
    assert (await client.get("/reports/new")).status_code == 403
    assert (await client.post("/repos", data={"csrf_token": csrf, "full_name": FULL})).status_code == 403
    await client.post("/logout", data={"csrf_token": csrf})
    assert (await client.get("/")).status_code == 303


async def test_admin_ve_todas_las_keys(client, tokens):
    await _login(client, "admin@example.com", "admin-password-1")
    page = await client.get("/settings/api-keys")
    assert page.text.count("rp_") >= 4
