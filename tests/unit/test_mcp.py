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
        templates = [t.uriTemplate for t in await client.list_resource_templates()]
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


async def test_tools_de_github_y_docs_exigen_scope(client, tokens, ctx, fake_github):
    """Una API key con solo 'mcp' pasa el verificador del endpoint pero no puede usar las tools."""
    from app.services import users

    async with ctx.sessionmaker() as session:
        editor = await users.get_user_by_email(session, "editor@example.com")
        _, only_mcp = await users.create_api_key(session, user=editor, name="solo-mcp", scopes=["mcp"])
        _, read_mcp = await users.create_api_key(session, user=editor, name="mcp-r", scopes=["read", "mcp"])
        await session.commit()

    async def call(token: str, name: str, arguments: dict) -> dict:
        resp = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={**MCP_HEADERS, **auth(token)},
        )  # fmt: skip
        return _rpc_result(resp)["result"]

    repo = {"owner": "octo", "repo": "demo"}
    for name, args in [("github_repo_summary", repo), ("github_search_repositories", {"query": "demo"})]:
        denied = await call(only_mcp.token, name, args)
        assert denied["isError"] is True
        assert "'read'" in denied["content"][0]["text"]
        assert (await call(read_mcp.token, name, args))["isError"] is False

    convert = {"text": "# Hola", "output_format": "markdown"}
    denied = await call(read_mcp.token, "docs_convert_document_tool", convert)
    assert denied["isError"] is True
    assert "'write'" in denied["content"][0]["text"]
    assert (await call(tokens.editor, "docs_convert_document_tool", convert))["isError"] is False
