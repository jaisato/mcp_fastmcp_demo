"""Plazo y cupo del conversor documental (proceso aparte: app/common/convert_worker.py)."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from app.common import document_converter
from app.rendering.render import RenderError, render_document
from tests.support import auth

# python-markdown es cuadrático con unos KB de "[" sin cerrar (3.11.3), de enlaces en un mismo párrafo
# (3.11.4) o de corchetes anidados "[" * n + "]" * n (3.11.5): cualquiera de ellas tarda decenas de
# segundos, y con el MB que admite la entrada, horas. Se combinan para que el plazo siga cortando
# aunque una versión posterior acelere uno de los casos.
PATHOLOGICAL = "[" * 20_000 + "\n\n" + "[a](http://e.com/x), " * 4_000 + "\n\n" + "[" * 10_000 + "]" * 10_000


def test_pathological_markdown_is_cut_off_by_the_timeout(tmp_path):
    started = time.monotonic()
    with pytest.raises(document_converter.ConversionTimeout, match="tiempo máximo"):
        document_converter.convert_document(PATHOLOGICAL, "markdown", "html", str(tmp_path), timeout=1)
    assert time.monotonic() - started < 10
    assert list(tmp_path.iterdir()) == []


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    # ProcessLookupError: el proceso se recoge entre el open() y el read() de /proc/<pid>/stat.
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_timeout_kills_what_the_worker_launched_and_removes_its_temp_files(tmp_path, monkeypatch):
    # Matando solo al worker, el pandoc que tuviera lanzado (DOCX) seguía vivo sin nadie que le aplicara un
    # plazo, y su directorio temporal se quedaba en /tmp. Este script hace de worker: deja un temporal a
    # medias, lanza un hijo que no acaba y espera.
    worker = tmp_path / "worker.sh"
    worker.write_text('#!/bin/sh\nmkdir "$TMPDIR/a-medias"\nsleep 300 &\necho $! > "$PID_FILE"\nwait\n')
    worker.chmod(0o755)
    temp_root, pid_file = tmp_path / "tmp", tmp_path / "pid"
    temp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp_root))
    monkeypatch.setenv("PID_FILE", str(pid_file))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(document_converter.sys, "executable", str(worker))
    try:
        with pytest.raises(document_converter.ConversionTimeout):
            document_converter.convert_document("# x", "markdown", "docx", str(tmp_path / "out"), timeout=2)
        grandchild = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while _alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(grandchild)
        assert list(temp_root.iterdir()) == []
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("output_format", ["markdown", "html"])
def test_subprocess_output_is_the_same_as_rendering_in_process(tmp_path, output_format):
    text = "# Título\n\nTexto con **negrita**, ñ y € y un [enlace](https://example.com).\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    result = document_converter.convert_document(text, "markdown", output_format, str(tmp_path))
    expected = render_document(text, "Título", [output_format])[output_format].content
    assert Path(str(result["path"])).read_bytes() == expected
    assert str(result["filename"]).endswith(".md" if output_format == "markdown" else ".html")


@pytest.mark.parametrize(("output_format", "magic"), [("pdf", b"%PDF"), ("docx", b"PK")])
def test_binary_formats_still_work(tmp_path, output_format, magic):
    result = document_converter.convert_document("# Hola\n\nmundo", "markdown", output_format, str(tmp_path))
    assert Path(str(result["path"])).read_bytes().startswith(magic)


def test_busy_converter_reports_busy_after_waiting(tmp_path, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(document_converter, "_SLOTS", slots)
    with pytest.raises(document_converter.ConverterBusy, match="ocupados"):
        document_converter.convert_document("# x", "markdown", "html", str(tmp_path), timeout=0.2)
    assert list(tmp_path.iterdir()) == []


def test_unexpected_worker_failure_does_not_leak_its_stderr(tmp_path, monkeypatch):
    def crashed(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 1, b"", b"Traceback ... File '/app/app/secret.py'")

    monkeypatch.setattr(document_converter, "_run_worker", crashed)
    with pytest.raises(RenderError) as info:
        document_converter.convert_document("# x", "markdown", "html", str(tmp_path))
    assert str(info.value) == "La conversión falló"


async def test_legacy_endpoint_maps_timeout_to_422_and_busy_to_503(client, tokens, ctx, monkeypatch):
    ctx.settings.convert_timeout_seconds = 1
    slow = await client.post(
        "/documents/convert",
        json={"text": PATHOLOGICAL, "output_format": "html"},
        headers=auth(tokens.editor),
    )
    assert slow.status_code == 422, slow.text
    assert "tiempo máximo" in slow.json()["detail"]["content"][0]

    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(document_converter, "_SLOTS", slots)
    ctx.settings.convert_timeout_seconds = 0.2
    busy = await client.post(
        "/documents/convert", json={"text": "# x", "output_format": "html"}, headers=auth(tokens.editor)
    )
    assert busy.status_code == 503, busy.text


def _run_worker(monkeypatch, source_format: str, output_format: str, data: bytes) -> tuple[int, bytes, str]:
    import io
    import sys

    from app.common import convert_worker

    stdout, stderr = io.TextIOWrapper(io.BytesIO()), io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    code = convert_worker.main(source_format, output_format)
    stdout.flush()
    return code, stdout.buffer.getvalue(), stderr.getvalue()  # type: ignore[attr-defined]


def test_worker_writes_the_rendered_document(monkeypatch):
    code, out, err = _run_worker(monkeypatch, "html", "markdown", "<h1>Hola</h1><p>ñ €</p>".encode())
    assert (code, err) == (0, "")
    assert out.decode("utf-8").startswith("# Hola")


def test_worker_reports_render_errors_with_their_message(monkeypatch):
    from app.rendering import render

    def failing(*_args, **_kwargs):
        raise RenderError("pandoc superó el tiempo máximo")

    monkeypatch.setattr(render, "render_document", failing)
    code, out, err = _run_worker(monkeypatch, "markdown", "docx", b"# x")
    assert (code, out, err) == (3, b"", "pandoc superó el tiempo máximo")


def test_render_error_from_the_worker_reaches_the_caller(tmp_path, monkeypatch):
    def render_failed(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 3, b"", "pandoc falló: sin memoria".encode())

    monkeypatch.setattr(document_converter, "_run_worker", render_failed)
    with pytest.raises(RenderError, match="pandoc falló: sin memoria"):
        document_converter.convert_document("# x", "markdown", "docx", str(tmp_path))
    assert list(tmp_path.iterdir()) == []
