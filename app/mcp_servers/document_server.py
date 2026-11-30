"""Servidor MCP del conversor documental."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from app.common.document_converter import convert_document
from app.config import get_settings
from app.context import get_context, has_context
from app.mcp_servers.auth import require_scope
from app.rendering.render import RenderError

mcp = FastMCP(
    "document-converter-fastmcp",
    instructions="Convierte Markdown, HTML o texto a markdown, HTML saneado, DOCX o PDF.",
)


@mcp.tool(annotations={"readOnlyHint": False, "idempotentHint": False, "openWorldHint": False})
def convert_document_tool(
    text: Annotated[str, Field(description="Contenido a convertir")] = "",
    source_format: Literal["markdown", "md", "text", "txt", "html", "htm"] = "markdown",
    output_format: Literal["markdown", "html", "docx", "pdf"] = "pdf",
    input_b64: Annotated[str | None, Field(description="Contenido en base64 (alternativa a text)")] = None,
) -> str:
    """Convert Markdown/HTML/text to markdown, HTML, DOCX or PDF. Returns output metadata as JSON."""
    # Escribe un fichero en el servidor y gasta CPU en WeasyPrint/pandoc: por /mcp
    # exige "write", igual que POST /documents/convert. En stdio el principal es el sistema.
    require_scope("write")
    settings = get_context().settings if has_context() else get_settings()
    try:
        result = convert_document(
            text,
            source_format,
            output_format,
            settings.legacy_output_dir,
            input_b64=input_b64,
            max_input_bytes=settings.max_convert_input_bytes,
            timeout=settings.convert_timeout_seconds,
        )
    except (ValueError, RenderError) as exc:
        raise ToolError(str(exc)) from exc
    # No se expone la ruta interna del servidor: solo el nombre y cómo descargarlo.
    payload = {k: v for k, v in result.items() if k != "path"}
    payload["download_path"] = f"/download/{result['filename']}"
    return json.dumps(payload, ensure_ascii=False)


if __name__ == "__main__":  # pragma: no cover
    from app.logging_setup import configure_logging

    configure_logging()
    mcp.run(transport="stdio", show_banner=False)
