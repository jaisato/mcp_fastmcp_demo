"""Servidores MCP: contrato de tools, llamadas in-memory y endpoint HTTP /mcp con Bearer."""

from __future__ import annotations

import json

import pytest
from fastmcp import Client

from app.mcp_servers.composed import build_server
from tests.support import FULL, auth

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}


def _rpc_result(resp) -> dict:
    text = resp.text
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        data = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        text = data[-1]
    return json.loads(text)


async def test_contrato_de_tools_prompts_y_resources(ctx, snapshot):
    async with Client(build_server()) as client:
        tools = sorted(t.name for t in await client.list_tools())
        prompts = sorted(p.name for p in await client.list_prompts())
        templates = [t.uri_template for t in await client.list_resource_templates()]
    assert tools == snapshot(name="tools")
    assert prompts == ["reports_release_announcement_prompt", "reports_weekly_status_prompt"]
    assert any("repopulse://reports/" in t for t in templates)


async def test_tools_de_github_via_mcp(ctx, fake_github):
    async with Client(build_server()) as client:
        summary = await client.call_tool("github_repo_summary", {"owner": "octo", "repo": "demo"})
        commits = await client.call_tool(
            "github_repo_latest_commits", {"owner": "octo", "repo": "demo", "limit": 2}
        )
        releases = await client.call_tool("github_list_releases", {"owner": "octo", "repo": "demo"})
        pulls = await client.call_tool(
            "github_list_pull_requests", {"owner": "octo", "repo": "demo", "state": "all"}
        )
        compare = await client.call_tool(
            "github_compare_refs", {"owner": "octo", "repo": "demo", "base": "v1.0.0", "head": "v1.1.0"}
        )
        search = await client.call_tool("github_search_repositories", {"query": "demo"})
        bad = await client.call_tool(
            "github_repo_summary", {"owner": "..", "repo": "user"}, raise_on_error=False
        )
        missing = await client.call_tool(
            "github_repo_summary", {"owner": "octo", "repo": "nope"}, raise_on_error=False
        )
    assert summary.data["full_name"] == FULL
    assert len(commits.data) == 2
    assert releases.data[0]["tag"] == "v1.1.0"
    assert {p["number"] for p in pulls.data} >= {12, 3}
    assert compare.data["total_commits"] == 5
    assert search.data[0]["full_name"] == FULL
    assert bad.is_error and "owner no valido" in bad.content[0].text
    assert missing.is_error


async def test_conversor_via_mcp(ctx):
    async with Client(build_server()) as client:
        result = await client.call_tool(
            "docs_convert_document_tool", {"text": "# Hola", "output_format": "html"}
        )
        too_big = await client.call_tool(
            "docs_convert_document_tool",
            {"text": "x" * 2_000_000, "output_format": "html"},
            raise_on_error=False,
        )
    payload = json.loads(result.content[0].text)
    assert "path" not in payload
    assert payload["download_path"] == f"/download/{payload['filename']}"
    assert too_big.is_error


async def test_generar_informe_y_leer_recurso(ctx, fake_github):
    async with Client(build_server()) as client:
        result = await client.call_tool(
            "reports_generate_repo_health", {"repository": FULL, "formats": ["markdown"], "wait_seconds": 10}
        )
        data = result.data
        assert data["status"] == "succeeded", data["error"]
        assert data["downloads"]["markdown"].endswith(f"/api/v1/reports/{data['run_id']}/artifacts/markdown")
        resource = await client.read_resource(data["resource_uri"])
        status = await client.call_tool("reports_get_status", {"run_id": data["run_id"]})
        recent = await client.call_tool("reports_list_recent", {"limit": 5})
        invalid = await client.call_tool("reports_get_status", {"run_id": "no-uuid"}, raise_on_error=False)
        bad_repo = await client.call_tool(
            "reports_generate_repo_health", {"repository": "x"}, raise_on_error=False
        )
        prompt = await client.get_prompt("reports_weekly_status_prompt", {"repositories": FULL})
    assert "# Salud del repositorio" in resource[0].text
    assert status.data["status"] == "succeeded"
    assert recent.data[0]["run_id"] == data["run_id"]
    assert invalid.is_error
    assert bad_repo.is_error
    assert FULL in prompt.messages[0].content.text


async def test_release_notes_y_semanal_via_mcp(ctx, fake_github):
    async with Client(build_server()) as client:
        notes = await client.call_tool(
            "reports_generate_release_notes", {"repository": FULL, "head": "v1.1.0", "formats": ["markdown"]}
        )
        weekly = await client.call_tool(
            "reports_generate_weekly_activity",
            {"repositories": [FULL], "formats": ["markdown"], "wait_seconds": 0},
        )
    assert notes.data["status"] == "succeeded"
    assert weekly.data["run_id"]


async def test_endpoint_http_mcp_requiere_bearer(client, tokens):
    resp = await client.post("/mcp", json=INIT, headers=MCP_HEADERS)
    assert resp.status_code == 401
    resp = await client.post("/mcp", json=INIT, headers={**MCP_HEADERS, **auth("rp_invalida_" + "x" * 30)})
    assert resp.status_code == 401
    forbidden = await client.post("/mcp", json=INIT, headers={**MCP_HEADERS, **auth(tokens.mcp_only)})
    assert forbidden.status_code == 403


async def test_endpoint_http_mcp_con_api_key(client, tokens, fake_github):
    headers = {**MCP_HEADERS, **auth(tokens.editor)}
    init = await client.post("/mcp", json=INIT, headers=headers)
    assert init.status_code == 200, init.text
    assert _rpc_result(init)["result"]["serverInfo"]["name"] == "repopulse"
    listed = await client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers
    )
    names = {t["name"] for t in _rpc_result(listed)["result"]["tools"]}
    assert "reports_generate_weekly_activity" in names
    call = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "reports_list_recent", "arguments": {"limit": 3}},
        },
        headers=headers,
    )  # fmt: skip
    result = _rpc_result(call)["result"]
    assert result["isError"] is False, result


@pytest.mark.parametrize("scope_token", ["viewer"])
async def test_tools_de_escritura_exigen_scope_write(client, tokens, ctx, scope_token):
    from app.services import users

    async with ctx.sessionmaker() as session:
        viewer = await users.get_user_by_email(session, "editor@example.com")
        _, key = await users.create_api_key(session, user=viewer, name="mcp-lectura", scopes=["read", "mcp"])
        await session.commit()
    headers = {**MCP_HEADERS, **auth(key.token)}
    call = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "reports_generate_repo_health", "arguments": {"repository": FULL}},
        },
        headers=headers,
    )  # fmt: skip
    result = _rpc_result(call)["result"]
    assert result["isError"] is True
    assert "write" in result["content"][0]["text"]


async def _mcp_key(ctx, scopes: list[str]) -> str:
    from app.services import users

    async with ctx.sessionmaker() as session:
        editor = await users.get_user_by_email(session, "editor@example.com")
        _, key = await users.create_api_key(session, user=editor, name="-".join(scopes), scopes=scopes)
        await session.commit()
    return key.token


async def _call_tool(client, token: str, name: str, arguments: dict) -> dict:
    call = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers={**MCP_HEADERS, **auth(token)},
    )
    return _rpc_result(call)["result"]


async def test_endpoint_mcp_aplica_el_rate_limit_por_api_key(client, ctx, tokens):
    """Antes /mcp no pasaba por el límite por key de REST; ahora comparte su contador."""
    ctx.rate_limiter._limit = 2  # type: ignore[attr-defined]
    first = await _call_tool(client, tokens.editor, "reports_list_recent", {"limit": 1})
    assert first["isError"] is False, first
    assert (await client.get("/api/v1/me", headers=auth(tokens.editor))).status_code == 200
    blocked = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "reports_list_recent", "arguments": {"limit": 1}},
        },
        headers={**MCP_HEADERS, **auth(tokens.editor)},
    )  # fmt: skip
    body = _rpc_result(blocked)
    assert "Demasiadas peticiones" in json.dumps(body, ensure_ascii=False), body
    # Otra key tiene su propio contador.
    other = await _call_tool(
        client, await _mcp_key(ctx, ["read", "mcp"]), "reports_list_recent", {"limit": 1}
    )
    assert other["isError"] is False, other


async def test_conversor_por_mcp_exige_scope_write(client, ctx, tokens):
    """POST /documents/convert exige "write"; la misma tool por /mcp solo pedía "mcp"."""
    for scopes in (["mcp"], ["read", "mcp"]):
        result = await _call_tool(
            client, await _mcp_key(ctx, scopes), "docs_convert_document_tool",
            {"text": "# Hola", "output_format": "markdown"},
        )  # fmt: skip
        assert result["isError"] is True, scopes
        assert "write" in result["content"][0]["text"]

    ok = await _call_tool(
        client, await _mcp_key(ctx, ["write", "mcp"]), "docs_convert_document_tool",
        {"text": "# Hola", "output_format": "markdown"},
    )  # fmt: skip
    assert ok["isError"] is False, ok


async def test_tools_de_github_por_mcp_exigen_scope_read(client, ctx, tokens, fake_github):
    result = await _call_tool(
        client, await _mcp_key(ctx, ["mcp"]), "github_repo_summary", {"owner": "octo", "repo": "demo"}
    )
    assert result["isError"] is True
    assert "read" in result["content"][0]["text"]
