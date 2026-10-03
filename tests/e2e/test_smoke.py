"""Smoke end-to-end contra el stack completo (``make test-e2e``).

API + worker + scheduler + Postgres + Valkey + RustFS + Mailpit, con GitHub simulado.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time

import httpx
import pytest

from tests._env import ORIGINAL

pytestmark = pytest.mark.e2e

BASE = ORIGINAL.get("E2E_BASE_URL")
STUB = ORIGINAL.get("E2E_STUB_URL", "http://github-stub:8081")
MAILPIT = ORIGINAL.get("E2E_MAILPIT_URL", "http://mailpit:8025")
REPO = "octo/demo"

if not BASE:
    pytest.skip("Define E2E_BASE_URL (make test-e2e)", allow_module_level=True)


@pytest.fixture(scope="module")
def token() -> str:
    out = subprocess.run(
        [sys.executable, "-m", "app.cli", "seed-dev"],
        env=ORIGINAL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    match = re.search(r"API key \(admin\): (rp_\S+)", out)
    assert match, out
    return match.group(1)


@pytest.fixture(scope="module")
def api(token):
    with httpx.Client(base_url=BASE, headers={"Authorization": f"Bearer {token}"}, timeout=90) as client:
        yield client


def _wait_run(api: httpx.Client, run_id: str, timeout: float = 90) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = api.get(f"/api/v1/reports/{run_id}", params={"wait": 20}).json()
        if run["status"] in {"succeeded", "failed"} and (not run.get("schedule_id") or run["deliveries"]):
            return run
        time.sleep(1)
    raise AssertionError(f"el informe {run_id} no terminó a tiempo")


def test_salud_del_stack():
    assert httpx.get(f"{BASE}/health").status_code == 200
    ready = httpx.get(f"{BASE}/ready").json()
    assert ready["checks"] == {"database": "ok", "redis": "ok", "storage": "ok"}, ready
    assert httpx.get(f"{BASE}/login").status_code == 200


def test_informe_via_worker_y_descarga_firmada(api):
    resp = api.post(
        "/api/v1/reports/weekly-activity",
        params={"wait": 60},
        json={"repositories": [REPO], "formats": ["pdf", "markdown", "docx"]},
    )
    assert resp.status_code in (200, 202), resp.text
    run = _wait_run(api, resp.json()["id"])
    assert run["status"] == "succeeded", run["error"]
    assert run["requested_by"].startswith("api_key:")
    download = api.get(f"/api/v1/reports/{run['id']}/artifacts/pdf", follow_redirects=False)
    assert download.status_code == 302
    assert "X-Amz-Signature" in download.headers["location"]
    markdown = api.get(f"/api/v1/reports/{run['id']}/markdown")
    assert "# Actividad semanal" in markdown.text


def test_programacion_con_entregas(api):
    schedule = api.post(
        "/api/v1/schedules",
        json={
            "name": "e2e",
            "kind": "repo_health",
            "params": {"repository": REPO},
            "cron": "0 6 * * *",
            "formats": ["pdf"],
            "channels": [
                {"type": "webhook", "url": f"{STUB}/webhook-sink", "secret": "e2e-secret"},
                {"type": "email", "to": ["equipo@example.com"], "attach": ["pdf"]},
            ],
        },
    )
    assert schedule.status_code == 201, schedule.text
    run = api.post(f"/api/v1/schedules/{schedule.json()['id']}/run").json()
    done = _wait_run(api, run["id"])
    assert done["status"] == "succeeded", done["error"]
    assert {d["channel"]: d["status"] for d in done["deliveries"]} == {"webhook": "sent", "email": "sent"}, (
        done
    )
    hooks = httpx.get(f"{STUB}/webhook-sink").json()
    assert any(h["body"]["run_id"] == run["id"] for h in hooks)
    assert all(h["headers"]["x-repopulse-signature"].startswith("sha256=") for h in hooks)
    messages = httpx.get(f"{MAILPIT}/api/v1/messages").json()["messages"]
    assert any("Salud del repositorio" in m["Subject"] for m in messages)
    api.delete(f"/api/v1/schedules/{schedule.json()['id']}")


def test_mcp_remoto(token):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "reports_list_recent", "arguments": {"limit": 3}}}  # fmt: skip
    resp = httpx.post(f"{BASE}/mcp", headers=headers, json=body, timeout=30)
    assert resp.status_code == 200, resp.text
    data_lines = [line[5:] for line in resp.text.splitlines() if line.startswith("data:")]
    result = json.loads(data_lines[-1] if data_lines else resp.text)["result"]
    assert result["isError"] is False
    assert (
        httpx.post(
            f"{BASE}/mcp", json=body, headers={k: v for k, v in headers.items() if k != "Authorization"}
        ).status_code
        == 401
    )
