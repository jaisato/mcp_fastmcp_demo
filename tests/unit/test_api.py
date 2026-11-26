"""API REST v1: auth, informes, repositorios, programaciones y API keys."""

from __future__ import annotations

import json

import httpx
import pytest

from tests.support import FULL, auth


async def test_health_y_ready(client):
    assert (await client.get("/health")).json()["status"] == "ok"
    ready = await client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "storage": "ok"}


async def test_openapi_documenta_los_endpoints(client):
    schema = (await client.get("/openapi.json")).json()
    assert "/api/v1/reports/weekly-activity" in schema["paths"]
    assert schema["paths"]["/github/repo-summary"]["post"]["deprecated"] is True


async def test_sin_api_key_401_y_key_invalida_401(client):
    assert (await client.get("/api/v1/reports")).status_code == 401
    resp = await client.get("/api/v1/reports", headers=auth("rp_deadbeef_" + "x" * 40))
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_scopes_insuficientes_403(client, tokens, fake_github):
    resp = await client.post(
        "/api/v1/reports/repo-health", json={"repository": FULL}, headers=auth(tokens.viewer)
    )
    assert resp.status_code == 403


async def test_me(client, tokens):
    data = (await client.get("/api/v1/me", headers=auth(tokens.editor))).json()
    assert data == {
        "email": "editor@example.com",
        "role": "editor",
        "scopes": ["mcp", "read", "write"],
        "via": "api_key",
    }


async def test_informe_semanal_completo(client, tokens, fake_github):
    resp = await client.post(
        "/api/v1/reports/weekly-activity?wait=10",
        json={"repositories": [FULL], "formats": ["markdown", "html", "pdf", "docx"]},
        headers=auth(tokens.editor),
    )
    assert resp.status_code == 200, resp.text
    run = resp.json()
    assert run["status"] == "succeeded", run["error"]
    assert run["summary_source"] == "llm"  # proveedor fake, repo público
    assert {a["format"] for a in run["artifacts"]} == {"markdown", "html", "pdf", "docx"}
    assert resp.headers["location"] == f"/api/v1/reports/{run['id']}"

    listing = (await client.get("/api/v1/reports?kind=weekly_activity", headers=auth(tokens.viewer))).json()
    assert listing["total"] == 1

    md = await client.get(f"/api/v1/reports/{run['id']}/markdown", headers=auth(tokens.viewer))
    assert md.status_code == 200
    assert "# Actividad semanal" in md.text
    assert "<script>" not in md.text

    pdf = await client.get(f"/api/v1/reports/{run['id']}/artifacts/pdf", headers=auth(tokens.viewer))
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert "attachment" in pdf.headers["content-disposition"]

    html = await client.get(f"/api/v1/reports/{run['id']}/artifacts/html", headers=auth(tokens.viewer))
    assert html.headers["content-type"].startswith("text/html")
    assert "Endpoint de informes" in html.text  # título de un PR mergeado


async def test_release_notes_escapa_html_de_los_commits(client, tokens, fake_github):
    fake_github.compare["commits"] = fake_github.commits  # incluye un commit con <script>
    run = (
        await client.post(
            "/api/v1/reports/release-notes?wait=5",
            json={"repository": FULL, "base": "v1.0.0", "head": "v1.1.0", "formats": ["html", "markdown"]},
            headers=auth(tokens.editor),
        )
    ).json()
    html = await client.get(f"/api/v1/reports/{run['id']}/artifacts/html", headers=auth(tokens.viewer))
    assert "<script>" not in html.text
    assert "&lt;script&gt;" in html.text


async def test_idempotency_key_reutiliza_la_ejecucion(client, tokens, fake_github):
    headers = {**auth(tokens.editor), "Idempotency-Key": "abc-123"}
    first = await client.post(
        "/api/v1/reports/repo-health?wait=5", json={"repository": FULL}, headers=headers
    )
    second = await client.post("/api/v1/reports/repo-health", json={"repository": FULL}, headers=headers)
    assert first.json()["id"] == second.json()["id"]
    assert second.headers["idempotent-replayed"] == "true"


async def test_repo_invalido_422(client, tokens):
    resp = await client.post(
        "/api/v1/reports/repo-health", json={"repository": "../../user"}, headers=auth(tokens.editor)
    )
    assert resp.status_code == 422


async def test_repo_inexistente_termina_en_fallo(client, tokens, fake_github):
    resp = await client.post(
        "/api/v1/reports/repo-health?wait=5", json={"repository": "octo/nope"}, headers=auth(tokens.editor)
    )
    run = resp.json()
    assert run["status"] == "failed"
    assert "No encontrado" in run["error"]
    missing = await client.get(f"/api/v1/reports/{run['id']}/artifacts/pdf", headers=auth(tokens.editor))
    assert missing.status_code == 404


async def test_release_notes_por_defecto_usa_la_release_anterior(client, tokens, fake_github):
    resp = await client.post(
        "/api/v1/reports/release-notes?wait=5",
        json={"repository": FULL, "head": "v1.1.0", "formats": ["markdown"]},
        headers=auth(tokens.editor),
    )
    run = resp.json()
    assert run["status"] == "succeeded", run["error"]
    assert run["params"]["head"] == "v1.1.0"
    assert "v1.0.0" in run["title"]


async def test_semanal_con_demasiados_repos_da_422_sin_llamar_a_github(client, tokens, ctx, fake_github):
    repos = [f"octo/repo{n}" for n in range(ctx.settings.report_max_repos + 1)]
    resp = await client.post(
        "/api/v1/reports/weekly-activity", json={"repositories": repos}, headers=auth(tokens.editor)
    )
    assert resp.status_code == 422, resp.text
    assert "Máximo" in resp.json()["detail"]
    assert fake_github.calls == []


async def test_rate_limit_por_api_key(client, tokens, ctx):
    ctx.rate_limiter._limit = 2  # type: ignore[attr-defined]
    codes = [(await client.get("/api/v1/me", headers=auth(tokens.viewer))).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


async def test_crud_repositorios(client, tokens, fake_github):
    created = await client.post(
        "/api/v1/repositories",
        json={"full_name": "Octo/Demo", "llm_allowed": False},
        headers=auth(tokens.editor),
    )
    assert created.status_code == 201, created.text
    repo = created.json()
    assert repo["full_name"] == "octo/demo"
    assert repo["default_branch"] == "main"
    dup = await client.post("/api/v1/repositories", json={"full_name": FULL}, headers=auth(tokens.editor))
    assert dup.status_code == 409
    patched = await client.patch(
        f"/api/v1/repositories/{repo['id']}", json={"llm_allowed": True}, headers=auth(tokens.editor)
    )
    assert patched.json()["llm_allowed"] is True
    assert len((await client.get("/api/v1/repositories", headers=auth(tokens.viewer))).json()) == 1
    assert (
        await client.delete(f"/api/v1/repositories/{repo['id']}", headers=auth(tokens.editor))
    ).status_code == 204
    assert (
        await client.delete(f"/api/v1/repositories/{repo['id']}", headers=auth(tokens.editor))
    ).status_code == 404
    missing = await client.post(
        "/api/v1/repositories", json={"full_name": "octo/nope"}, headers=auth(tokens.editor)
    )
    assert missing.status_code == 404


async def test_llm_bloqueado_por_repositorio(client, tokens, fake_github):
    await client.post(
        "/api/v1/repositories", json={"full_name": FULL, "llm_allowed": False}, headers=auth(tokens.editor)
    )
    run = (
        await client.post(
            "/api/v1/reports/repo-health?wait=5",
            json={"repository": FULL, "formats": ["markdown"]},
            headers=auth(tokens.editor),
        )
    ).json()
    assert run["summary_source"] == "deterministic"


async def test_programaciones_crud_preview_y_ejecucion(client, tokens, fake_github):
    received: list[httpx.Request] = []

    def hook(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(204)

    fake_github.router.post("https://hooks.example.test/rp").mock(side_effect=hook)
    body = {
        "name": "Semanal",
        "kind": "weekly_activity",
        "params": {"repositories": [FULL]},
        "cron": "0 8 * * 1",
        "timezone": "Europe/Madrid",
        "formats": ["pdf"],
        "channels": [{"type": "webhook", "url": "https://hooks.example.test/rp", "secret": "s3cr3t"}],
    }
    created = await client.post("/api/v1/schedules", json=body, headers=auth(tokens.editor))
    assert created.status_code == 201, created.text
    schedule = created.json()
    assert schedule["channels"] == [{"type": "webhook", "description": "webhook → hooks.example.test"}]
    assert schedule["next_run_at"]

    preview = await client.get(
        "/api/v1/schedules/preview",
        params={"cron": "*/30 * * * *", "timezone": "UTC"},
        headers=auth(tokens.viewer),
    )
    assert len(preview.json()["next_runs"]) == 5
    bad = await client.post(
        "/api/v1/schedules", json={**body, "cron": "* * * * *"}, headers=auth(tokens.editor)
    )
    assert bad.status_code == 422
    bad_channel = await client.post(
        "/api/v1/schedules",
        json={**body, "channels": [{"type": "slack", "webhook_url": "https://evil.example/x"}]},
        headers=auth(tokens.editor),
    )
    assert bad_channel.status_code == 422

    run = (await client.post(f"/api/v1/schedules/{schedule['id']}/run", headers=auth(tokens.editor))).json()
    detail = (await client.get(f"/api/v1/reports/{run['id']}?wait=5", headers=auth(tokens.editor))).json()
    assert detail["status"] == "succeeded", detail["error"]
    assert detail["deliveries"][0]["status"] == "sent"
    assert len(received) == 1
    payload = json.loads(received[0].content)
    assert payload["event"] == "report.completed"
    assert received[0].headers["x-repopulse-signature"].startswith("sha256=")

    patched = await client.patch(
        f"/api/v1/schedules/{schedule['id']}",
        json={"enabled": False, "name": "Pausada"},
        headers=auth(tokens.editor),
    )
    assert patched.json()["enabled"] is False
    assert patched.json()["next_run_at"] is None
    assert (
        await client.get(f"/api/v1/schedules/{schedule['id']}", headers=auth(tokens.viewer))
    ).status_code == 200
    assert len((await client.get("/api/v1/schedules", headers=auth(tokens.viewer))).json()) == 1
    assert (
        await client.delete(f"/api/v1/schedules/{schedule['id']}", headers=auth(tokens.editor))
    ).status_code == 204


async def test_api_keys_solo_admin(client, tokens):
    assert (await client.get("/api/v1/api-keys", headers=auth(tokens.editor))).status_code == 403
    created = await client.post(
        "/api/v1/api-keys",
        json={"name": "ci", "scopes": ["read"], "user_email": "viewer@example.com", "expires_in_days": 30},
        headers=auth(tokens.admin),
    )
    assert created.status_code == 201, created.text
    key = created.json()
    assert key["token"].startswith("rp_")
    assert (await client.get("/api/v1/me", headers=auth(key["token"]))).status_code == 200
    too_much = await client.post(
        "/api/v1/api-keys", json={"name": "x", "scopes": ["write"], "user_email": "viewer@example.com"},
        headers=auth(tokens.admin),
    )  # fmt: skip
    assert too_much.status_code == 422
    unknown = await client.post(
        "/api/v1/api-keys", json={"name": "x", "user_email": "nadie@example.com"}, headers=auth(tokens.admin)
    )
    assert unknown.status_code == 422
    listing = (await client.get("/api/v1/api-keys", headers=auth(tokens.admin))).json()
    assert len(listing) == 5
    revoked = await client.delete(f"/api/v1/api-keys/{key['id']}", headers=auth(tokens.admin))
    assert revoked.json()["revoked_at"] is not None
    assert (await client.get("/api/v1/me", headers=auth(key["token"]))).status_code == 401


@pytest.mark.parametrize("path", ["/metrics"])
async def test_metrics_protegido_con_token(client, ctx, path):
    from pydantic import SecretStr

    assert (await client.get(path)).status_code == 200
    ctx.settings.metrics_token = SecretStr("m3tr1cs")
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=auth("m3tr1cs"))).status_code == 200
