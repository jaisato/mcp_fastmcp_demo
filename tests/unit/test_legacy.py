"""Endpoints heredados de la demo (compatibilidad) y conversor documental."""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path

import pytest

from app.common import document_converter, github_api
from app.main import cleanup_legacy_outputs
from tests.support import FULL, auth


async def test_legacy_requiere_api_key_si_no_es_publico(client):
    assert (await client.post("/github/repo-summary", json={})).status_code == 401


async def test_legacy_repo_summary_y_busqueda(client, tokens, fake_github):
    resp = await client.post(
        "/github/repo-summary", json={"owner": "octo", "repo": "demo"}, headers=auth(tokens.viewer)
    )
    assert resp.status_code == 200
    envelope = resp.json()
    assert envelope["is_error"] is False
    assert FULL in envelope["content"][0]
    search = await client.post(
        "/github/search", json={"query": "demo", "limit": 3}, headers=auth(tokens.viewer)
    )
    assert search.json()["is_error"] is False


@pytest.mark.parametrize(
    ("body", "status"),
    [({"owner": "..", "repo": "user"}, 422), ({"owner": "octo", "repo": "nope"}, 404)],
)
async def test_legacy_mapea_errores_a_http(client, tokens, fake_github, body, status):
    resp = await client.post("/github/repo-summary", json=body, headers=auth(tokens.viewer))
    assert resp.status_code == status
    assert resp.json()["detail"]["is_error"] is True


@pytest.mark.parametrize(("forced", "status"), [(500, 502), (429, 503)])
async def test_legacy_fallo_de_github_no_responde_200(client, tokens, fake_github, forced, status):
    fake_github.fail_with[f"/repos/{FULL}"] = forced
    resp = await client.post(
        "/github/repo-summary", json={"owner": "octo", "repo": "demo"}, headers=auth(tokens.viewer)
    )
    assert resp.status_code == status
    detail = resp.json()["detail"]
    assert detail["is_error"] is True
    assert str(forced) in detail["content"][0]


@pytest.mark.parametrize("repo", [".", "..", "a/b", ""])
async def test_legacy_repo_invalido_no_llega_a_github(client, tokens, fake_github, repo):
    resp = await client.post(
        "/github/repo-summary", json={"owner": "octo", "repo": repo}, headers=auth(tokens.viewer)
    )
    assert resp.status_code == 422
    assert fake_github.calls == []


@pytest.mark.parametrize("body", [{"query": "x", "limit": 10_000}, {"query": ""}])
async def test_legacy_busqueda_invalida_no_llega_a_github(client, tokens, fake_github, body):
    resp = await client.post("/github/search", json=body, headers=auth(tokens.viewer))
    assert resp.status_code == 422
    assert fake_github.calls == []


async def test_legacy_convertir_y_descargar(client, tokens, ctx):
    forbidden = await client.post("/documents/convert", json={}, headers=auth(tokens.viewer))
    assert forbidden.status_code == 403
    resp = await client.post(
        "/documents/convert",
        json={"text": "# Hola\n\n<script>x</script>", "output_format": "html"},
        headers=auth(tokens.editor),
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "path" not in payload
    download = await client.get(payload["download_path"], headers=auth(tokens.viewer))
    assert download.status_code == 200
    assert "<script>" not in download.text
    for bad in ("/download/..%2F..%2Fetc%2Fpasswd", "/download/..bad", "/download/no-existe.pdf"):
        assert (await client.get(bad, headers=auth(tokens.viewer))).status_code == 404
    outside = Path(ctx.settings.legacy_output_dir).parent / "outside-secret.txt"
    outside.write_text("secret")
    escape_link = Path(ctx.settings.legacy_output_dir) / "escape.txt"
    escape_link.symlink_to(outside)
    try:
        assert (await client.get("/download/escape.txt", headers=auth(tokens.viewer))).status_code == 404
    finally:
        escape_link.unlink(missing_ok=True)
        outside.unlink(missing_ok=True)
    invalid = await client.post(
        "/documents/convert", json={"text": "x", "output_format": "odt"}, headers=auth(tokens.editor)
    )
    assert invalid.status_code == 422


async def test_legacy_publico_en_desarrollo(client, ctx, fake_github):
    ctx.settings.legacy_public = True
    resp = await client.post("/github/repo-summary", json={"owner": "octo", "repo": "demo"})
    assert resp.status_code == 200


def test_convert_document_formatos_y_limites(tmp_path):
    html = document_converter.convert_document(
        None,
        "html",
        "markdown",
        str(tmp_path),
        input_b64=base64.b64encode(b"<h1>Hola</h1><p>mundo</p>").decode(),
    )
    assert Path(html["path"]).read_text().startswith("# Hola")
    assert html["mime"] == "text/markdown"
    with pytest.raises(document_converter.InputTooLarge):
        document_converter.convert_document("x" * 20, "text", "html", str(tmp_path), max_input_bytes=10)
    with pytest.raises(ValueError, match="base64"):
        document_converter.convert_document(None, "md", "html", str(tmp_path), input_b64="%%%")
    with pytest.raises(ValueError, match="output_format"):
        document_converter.convert_document("x", "md", "rtf", str(tmp_path))


def test_convert_document_rechaza_base64_enorme_sin_decodificarlo(tmp_path, monkeypatch):
    def never(*_args, **_kwargs):
        raise AssertionError("no debe decodificarse una entrada que ya supera el máximo")

    monkeypatch.setattr(document_converter.base64, "b64decode", never)
    oversized = base64.b64encode(b"x" * 1000).decode()
    with pytest.raises(document_converter.InputTooLarge):
        document_converter.convert_document(
            None, "md", "html", str(tmp_path), input_b64=oversized, max_input_bytes=100
        )
    monkeypatch.undo()
    # En el límite exacto se sigue aceptando (la cota previa no es más estricta que la real).
    exact = base64.b64encode(b"x" * 100).decode()
    result = document_converter.convert_document(
        None, "md", "markdown", str(tmp_path), input_b64=exact, max_input_bytes=100
    )
    assert Path(result["path"]).read_text().startswith("x" * 100)
    assert document_converter.normalize_to_markdown("x", "rst") == "x"
    assert document_converter._html_to_text("<p>a</p><p>b</p>") == "a\nb"
    assert document_converter._title_of("sin título") == "Documento convertido"


async def test_funciones_legacy_de_github_api(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.test")
    assert (await github_api.repo_summary("octo", "demo"))["full_name"] == FULL
    assert len(await github_api.repo_latest_commits("octo", "demo", limit=3)) == 3
    assert (await github_api.search_repositories("demo"))[0]["full_name"] == FULL


def test_limpieza_de_salidas_legacy(tmp_path):
    old = tmp_path / "converted_document_old.pdf"
    new = tmp_path / "converted_document_new.pdf"
    other = tmp_path / "otro.txt"
    for f in (old, new, other):
        f.write_text("x")
    past = time.time() - 10 * 3600
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    assert cleanup_legacy_outputs(str(tmp_path), max_age_hours=5) == 1
    assert not old.exists() and new.exists() and other.exists()
    assert cleanup_legacy_outputs(str(tmp_path / "no-existe"), 1) == 0
