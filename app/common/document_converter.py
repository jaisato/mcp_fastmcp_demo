"""Conversor documental (API compatible con la demo original).

Ahora reutiliza el pipeline de render de informes: HTML saneado, PDF con
WeasyPrint y DOCX con pandoc, con límites de tamaño de entrada.
"""

from __future__ import annotations

import base64
import binascii
import pathlib
from typing import cast
from uuid import uuid4

from bs4 import BeautifulSoup
from markdownify import markdownify as md

from app.rendering.render import render_document
from app.reports.models import OutputFormat

SUPPORTED_OUTPUTS: tuple[str, ...] = ("markdown", "html", "docx", "pdf")
DEFAULT_MAX_INPUT_BYTES = 1_000_000
_LEGACY_MIME = {
    "markdown": "text/markdown",
    "html": "text/html",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class InputTooLarge(ValueError):
    pass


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
    markdown_text = normalize_to_markdown(raw, source_format)
    fmt = cast(OutputFormat, output_format)
    artifact = render_document(markdown_text or " ", _title_of(markdown_text), [fmt])[fmt]
    out_dir = pathlib.Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"converted_document_{uuid4().hex}.{artifact.extension}"
    out.write_bytes(artifact.content)
    return {
        "filename": out.name,
        "path": str(out),
        "bytes": out.stat().st_size,
        "mime": _LEGACY_MIME[output_format],
    }
