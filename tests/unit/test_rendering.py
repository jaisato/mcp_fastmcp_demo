"""Render: escape de datos no confiables, HTML saneado, PDF y DOCX reales."""

from __future__ import annotations

import io
from datetime import UTC, datetime

import pytest
from docx import Document
from pypdf import PdfReader

from app.rendering import render
from app.reports.builders import build_release_notes, build_repo_health, build_weekly_report
from tests import support

FIXED_NOW = datetime(2026, 9, 21, 12, 0, tzinfo=UTC)


@pytest.fixture
def notes():
    compare = support.compare_data(FIXED_NOW)
    compare["commits"] = support.commits_data(FIXED_NOW)
    return build_release_notes(support.repo_data(FIXED_NOW), compare, "v1.0.0", "v1.1.0", FIXED_NOW)


def test_md_escape_neutraliza_markdown_y_html():
    assert render.md_escape("<img src=x onerror=1> *negrita* [x](y) | a\nb") == (
        "&lt;img src=x onerror=1&gt; \\*negrita\\* \\[x\\](y) \\| a b"
    )
    assert render.md_escape(None) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://github.com/o/r", "https://github.com/o/r"), ("javascript:alert(1)", "#"), ("http://x", "#"),
     ("https://x.com/a b", "#"), (None, "#")],
)  # fmt: skip
def test_safe_url(url, expected):
    assert render.safe_url(url) == expected


def test_formatos():
    assert render.format_dt(FIXED_NOW) == "2026-09-21 12:00 UTC"
    assert render.format_dt(FIXED_NOW.date()) == "2026-09-21"
    assert render.format_dt(None) == "—"
    assert render.format_hours(None) == "—"
    assert render.format_hours(5) == "5.0 h"
    assert render.format_hours(72) == "3.0 d"


def test_markdown_de_release_notes(notes, snapshot):
    notes.summary = "- Resumen de prueba."
    assert render.render_markdown(notes) == snapshot


def test_markdown_semanal_y_salud(snapshot):
    weekly = build_weekly_report([], FIXED_NOW.date(), FIXED_NOW.date(), FIXED_NOW, 14)
    health = build_repo_health(support.repo_data(FIXED_NOW), [], [], [], [], None, [], now=FIXED_NOW)
    assert render.render_markdown(weekly) == snapshot(name="weekly")
    assert render.render_markdown(health) == snapshot(name="health")


def test_html_saneado_sin_scripts_ni_urls_peligrosas():
    html = render.markdown_to_html_fragment(
        "# T\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1)) <img src=x onerror=alert(1)>\n\n"
        "| a | b |\n|---|--:|\n| 1 | 2 |"
    )
    assert "<script" not in html and "onerror" not in html and "javascript:" not in html
    assert '<td align="right">2</td>' in html


def test_render_report_todos_los_formatos(notes):
    artifacts = render.render_report(notes, ["markdown", "html", "pdf", "docx", "pdf"])
    assert list(artifacts) == ["markdown", "html", "pdf", "docx"]
    html = artifacts["html"].content.decode()
    assert "<script>alert" not in html
    assert "Content-Security-Policy" not in html  # la CSP la pone el servidor, no el documento
    pdf_text = "".join(page.extract_text() for page in PdfReader(io.BytesIO(artifacts["pdf"].content)).pages)
    assert "Release notes" in pdf_text
    doc = Document(io.BytesIO(artifacts["docx"].content))
    assert doc.core_properties.title == notes.title
    assert any("Nuevas funcionalidades" in p.text for p in doc.paragraphs)
    assert artifacts["docx"].mime.startswith("application/vnd.openxmlformats")


def test_docx_elimina_imagenes_y_raw(tmp_path):
    secret = tmp_path / "secreto.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    content = render.markdown_to_docx(
        f"Texto ![alt]({secret}) ![r](https://example.com/x.png)\n\n```{{=openxml}}\n<w:p/>\n```", title="T"
    )
    doc = Document(io.BytesIO(content))
    assert not doc.inline_shapes
    assert "alt" in "".join(p.text for p in doc.paragraphs)


def test_strip_unsafe_nodes():
    ast = {
        "blocks": [
            {"t": "RawBlock", "c": ["html", "<x>"]},
            {"t": "Para", "c": [{"t": "RawInline", "c": ["html", "<b>"]}]},
        ]
    }
    assert render.strip_unsafe_nodes(ast) == {"blocks": [{"t": "Para", "c": [{"t": "Str", "c": ""}]}]}


def test_formato_desconocido():
    with pytest.raises(render.RenderError):
        render.render_document("# x", "x", ["odt"])  # type: ignore[list-item]


def test_pdf_no_carga_recursos_externos():
    html = render.html_document("t", '<p>x</p><img src="http://169.254.169.254/latest/meta-data">')
    assert render.html_to_pdf(html).startswith(b"%PDF")
