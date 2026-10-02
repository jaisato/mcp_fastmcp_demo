"""Render de informes: Jinja -> Markdown canónico -> HTML saneado -> PDF / DOCX.

Seguridad:
- Todo texto que viene de GitHub pasa por el filtro ``md`` (escapa HTML y
  sintaxis Markdown) y el HTML final se sanea con nh3 (allowlist).
- WeasyPrint solo puede cargar recursos ``data:`` (sin SSRF por imágenes).
- pandoc recibe un AST sin imágenes ni contenido raw: no descarga ni lee ficheros.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import markdown as md_lib
import nh3
from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from app.reports.models import OutputFormat

MIME_TYPES: dict[str, str] = {
    "markdown": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
EXTENSIONS: dict[str, str] = {"markdown": "md", "html": "html", "pdf": "pdf", "docx": "docx"}

_ALLOWED_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "code", "div", "em", "h1", "h2", "h3", "h4", "h5", "h6",
    "hr", "i", "li", "ol", "p", "pre", "small", "span", "strong", "sub", "sup", "table", "tbody",
    "td", "th", "thead", "tr", "ul", "del",
}  # fmt: skip
_ALLOWED_ATTRS = {"a": {"href", "title"}, "td": {"align"}, "th": {"align"}, "*": {"class", "id"}}
_MD_SPECIAL_RE = re.compile(r"([\\`*_\[\]|#!{}])")


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class RenderedArtifact:
    format: OutputFormat
    content: bytes
    mime: str
    extension: str


# -------------------------------------------------------------- filtros
def md_escape(value: Any) -> str:
    """Texto no confiable -> Markdown inerte (una línea)."""
    if value is None:
        return ""
    text = " ".join(str(value).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _MD_SPECIAL_RE.sub(r"\\\1", text)


def safe_url(value: Any) -> str:
    url = str(value or "")
    return url if url.startswith("https://") and not re.search(r"[\s()<>]", url) else "#"


def format_dt(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M UTC")
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "—")


def format_hours(value: Any) -> str:
    if value is None:
        return "—"
    hours = float(value)
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} d"


def _env() -> Environment:
    env = Environment(
        loader=PackageLoader("app.rendering", "templates"),
        autoescape=select_autoescape(enabled_extensions=("html.j2",), default_for_string=False),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters.update(md=md_escape, url=safe_url, dt=format_dt, hours=format_hours)
    return env


_ENV = _env()


# ------------------------------------------------------------- pipeline
def render_markdown(report: Any) -> str:
    template = _ENV.get_template(f"{report.kind}.md.j2")
    text = template.render(report=report)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def markdown_to_html_fragment(markdown_text: str) -> str:
    html = md_lib.markdown(
        markdown_text,
        extensions=["tables", "fenced_code", "sane_lists"],
        extension_configs={"tables": {"use_align_attribute": True}},
    )
    return nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRS,
        url_schemes={"https", "http", "mailto"},
        link_rel="noopener noreferrer",
    )


def html_document(title: str, body_html: str, *, subtitle: str | None = None) -> str:
    return _ENV.get_template("document.html.j2").render(title=title, subtitle=subtitle, body=body_html)


def html_to_pdf(html: str) -> bytes:
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, timeout=5)
    pdf = HTML(string=html, url_fetcher=fetcher, base_url=None).write_pdf()
    if not pdf:
        raise RenderError("WeasyPrint no devolvió contenido")
    return bytes(pdf)


def _run_pandoc(args: list[str], stdin: bytes, timeout: float) -> bytes:
    try:
        proc = subprocess.run(  # noqa: S603
            ["pandoc", *args],  # noqa: S607
            input=stdin,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RenderError("pandoc no está instalado") from exc
    except subprocess.TimeoutExpired as exc:
        raise RenderError("pandoc superó el tiempo máximo") from exc
    if proc.returncode != 0:
        raise RenderError(f"pandoc falló: {proc.stderr.decode(errors='replace')[:300]}")
    return proc.stdout


def strip_unsafe_nodes(node: Any) -> Any:
    """Quita del AST de pandoc las imágenes (que pandoc descargaría o leería del disco) y el contenido raw."""
    if isinstance(node, list):
        return [strip_unsafe_nodes(n) for n in node if not (isinstance(n, dict) and n.get("t") == "RawBlock")]
    if isinstance(node, dict):
        kind = node.get("t")
        if kind == "Image":
            _attr, alt, _target = node["c"]
            return {"t": "Span", "c": [["", [], []], strip_unsafe_nodes(alt)]}
        if kind == "RawInline":
            return {"t": "Str", "c": ""}
        return {k: strip_unsafe_nodes(v) for k, v in node.items()}
    return node


def markdown_to_docx(markdown_text: str, *, title: str, timeout: float = 60.0) -> bytes:
    # El título va en los metadatos del documento; se quita el H1 inicial para no duplicarlo.
    body = markdown_text
    if body.startswith("# "):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    ast = json.loads(
        _run_pandoc(
            ["--from=markdown+pipe_tables-raw_html-raw_attribute", "--to=json"], body.encode("utf-8"), timeout
        )
    )
    safe_ast = strip_unsafe_nodes(ast)
    with tempfile.TemporaryDirectory(prefix="repopulse-docx-") as tmp:
        out = Path(tmp) / "out.docx"
        _run_pandoc(
            ["--from=json", "--to=docx", f"--metadata=title:{title}", "--output", str(out)],
            json.dumps(safe_ast).encode("utf-8"),
            timeout,
        )
        return out.read_bytes()


def render_document(
    markdown_text: str, title: str, formats: list[OutputFormat], *, subtitle: str | None = None
) -> dict[OutputFormat, RenderedArtifact]:
    results: dict[OutputFormat, RenderedArtifact] = {}
    html_doc: str | None = None
    for fmt in dict.fromkeys(formats):  # sin duplicados, orden estable
        if fmt == "markdown":
            content = markdown_text.encode("utf-8")
        elif fmt in ("html", "pdf"):
            if html_doc is None:
                html_doc = html_document(title, markdown_to_html_fragment(markdown_text), subtitle=subtitle)
            content = html_doc.encode("utf-8") if fmt == "html" else html_to_pdf(html_doc)
        elif fmt == "docx":
            content = markdown_to_docx(markdown_text, title=title)
        else:
            raise RenderError(f"Formato no soportado: {fmt}")
        results[fmt] = RenderedArtifact(fmt, content, MIME_TYPES[fmt], EXTENSIONS[fmt])
    return results


def render_report(report: Any, formats: list[OutputFormat]) -> dict[OutputFormat, RenderedArtifact]:
    subtitle = f"Generado por RepoPulse el {format_dt(report.generated_at)}"
    return render_document(render_markdown(report), report.title, formats, subtitle=subtitle)
