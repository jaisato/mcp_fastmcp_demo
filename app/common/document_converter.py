"""Conversor documental (API compatible con la demo original).

Ahora reutiliza el pipeline de render de informes: HTML saneado, PDF con
WeasyPrint y DOCX con pandoc, con límites de tamaño de entrada.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
from uuid import uuid4

from bs4 import BeautifulSoup
from markdownify import markdownify as md

from app.rendering.render import EXTENSIONS, RenderError

SUPPORTED_OUTPUTS: tuple[str, ...] = ("markdown", "html", "docx", "pdf")
DEFAULT_MAX_INPUT_BYTES = 1_000_000
# Plazo de cada conversión, que se hace en un proceso aparte (app/common/convert_worker.py). Un documento
# legítimo de 1 MB tarda unos 23 s en PDF con WeasyPrint; una entrada patológica para python-markdown, horas.
DEFAULT_TIMEOUT_SECONDS = 60.0
# Conversiones a la vez; las demás esperan turno hasta el mismo plazo y, si no lo consiguen, ConverterBusy.
_SLOTS = threading.BoundedSemaphore(os.cpu_count() or 2)
_RENDER_FAILED = 3  # código de salida de convert_worker.py cuando el render falla con un RenderError
# Raíz del proyecto: el worker se ejecuta con ``-m app.common.convert_worker`` desde aquí.
_PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
_LEGACY_MIME = {
    "markdown": "text/markdown",
    "html": "text/html",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class InputTooLarge(ValueError):
    pass


class ConversionTimeout(ValueError):
    """La conversión agotó su plazo: depende de la entrada (422 en el endpoint legacy)."""


class ConverterBusy(RenderError):
    """Todas las conversiones permitidas a la vez seguían en curso durante el plazo (503 en el legacy)."""


def _read_input(text: str | None = None, input_b64: str | None = None) -> str:
    if input_b64:
        try:
            return base64.b64decode(input_b64, validate=True).decode("utf-8", errors="replace")
        except (binascii.Error, ValueError) as exc:
            raise ValueError("input_b64 no es base64 válido") from exc
    return text or ""


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    return soup.get_text("\n")


def normalize_to_markdown(content: str, source_format: str = "markdown") -> str:
    source_format = (source_format or "markdown").lower()
    if source_format in {"markdown", "md", "text", "txt"}:
        return content
    if source_format in {"html", "htm"}:
        return str(md(content, heading_style="ATX"))
    return content


def _title_of(markdown_text: str) -> str:
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()[:120] or "Documento convertido"
    return "Documento convertido"


def convert_document(
    text: str | None,
    source_format: str,
    output_format: str,
    output_dir: str,
    input_b64: str | None = None,
    *,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, object]:
    output_format = (output_format or "").lower()
    if output_format not in SUPPORTED_OUTPUTS:
        raise ValueError("output_format must be markdown, html, docx or pdf")
    # Cota previa sin decodificar: base64 ocupa 4/3 del original y un carácter
    # UTF-8 al menos un byte, así que una entrada más larga que esto ya supera el
    # máximo. Antes se decodificaba (y se copiaba a UTF-8) entera para medirla.
    if (input_b64 and len(input_b64) > (max_input_bytes + 2) // 3 * 4 + 4) or (
        not input_b64 and text and len(text) > max_input_bytes
    ):
        raise InputTooLarge(f"La entrada supera el máximo de {max_input_bytes} bytes")
    raw = _read_input(text, input_b64)
    if len(raw.encode("utf-8")) > max_input_bytes:
        raise InputTooLarge(f"La entrada supera el máximo de {max_input_bytes} bytes")
    content = _convert_in_subprocess(raw, source_format, output_format, timeout)
    out_dir = pathlib.Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"converted_document_{uuid4().hex}.{EXTENSIONS[output_format]}"
    out.write_bytes(content)
    return {
        "filename": out.name,
        "path": str(out),
        "bytes": out.stat().st_size,
        "mime": _LEGACY_MIME[output_format],
    }


def _convert_in_subprocess(raw: str, source_format: str, output_format: str, timeout: float) -> bytes:
    """``render_document`` de la entrada en convert_worker.py, un proceso que muere al agotar ``timeout``.

    En el propio proceso no había forma de pararlo: python-markdown con unos KB de ``[`` sin cerrar (3.11.3),
    de enlaces en un mismo párrafo (3.11.4) o de corchetes anidados (3.11.5) tardaba horas, y la tool MCP o
    POST /documents/convert dejaban un hilo del servidor ocupado todo ese tiempo, al alcance de cualquier
    API key con ``write``.
    """
    if not _SLOTS.acquire(timeout=timeout):
        raise ConverterBusy("Todos los conversores están ocupados; reintenta más tarde")
    try:
        done = _run_worker(source_format, output_format, raw.encode("utf-8", "surrogatepass"), timeout)
    except subprocess.TimeoutExpired:
        # _run_worker ya ha matado y recogido el proceso y lo que hubiera lanzado.
        raise ConversionTimeout(
            f"La conversión superó el tiempo máximo ({timeout:g} s); simplifica o acorta el documento"
        ) from None
    finally:
        _SLOTS.release()
    if done.returncode == 0:
        return done.stdout
    if done.returncode == _RENDER_FAILED:
        raise RenderError(done.stderr.decode("utf-8", "replace"))
    # Fallo inesperado del worker: su stderr puede llevar rutas del servidor, así que no se reenvía.
    raise RenderError("La conversión falló")


def _run_worker(
    source_format: str, output_format: str, data: bytes, timeout: float
) -> subprocess.CompletedProcess[bytes]:
    """convert_worker.py con ``data`` en stdin, como ``subprocess.run``, pero en su sesión y con su TMPDIR.

    Al vencer el plazo se mata el grupo entero. Matando solo al worker, el pandoc que tuviera lanzado (DOCX)
    seguía vivo sin plazo, porque era el worker quien se lo aplicaba: pandoc también es lento con unos KB de
    ``[``, así que cada petición dejaba un proceso gastando CPU con el cupo ya liberado, y su directorio
    temporal en /tmp (tmpfs en producción). El TMPDIR propio se borra aquí pase lo que pase.
    """
    with tempfile.TemporaryDirectory(prefix="repopulse-convert-") as tmp:
        # Programa fijo y sin shell; el contenido solo viaja por stdin y los formatos ya están validados.
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "app.common.convert_worker", source_format, output_format],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=_PROJECT_ROOT,
            env={**os.environ, "TMPDIR": tmp},
            start_new_session=True,
        )
        with proc:
            try:
                stdout, stderr = proc.communicate(data, timeout=timeout)
            finally:
                if proc.returncode is None:  # sin recoger: venció el plazo o se interrumpió la espera
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
