from __future__ import annotations
import base64, os, subprocess, tempfile, pathlib, shutil
from typing import Literal
from uuid import uuid4
from markdownify import markdownify as md
import markdown
from bs4 import BeautifulSoup
from docx import Document
from docx.shared import Pt
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet

OutputFormat = Literal['markdown','html','docx','pdf']

def _read_input(text: str | None = None, input_b64: str | None = None) -> str:
    if input_b64:
        return base64.b64decode(input_b64).decode('utf-8', errors='replace')
    return text or ''

def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, 'html.parser')
    return soup.get_text('\n')

def normalize_to_markdown(content: str, source_format: str = 'markdown') -> str:
    source_format = (source_format or 'markdown').lower()
    if source_format in {'markdown','md','text','txt'}:
        return content
    if source_format in {'html','htm'}:
        return md(content, heading_style='ATX')
    return content

def convert_document(text: str | None, source_format: str, output_format: OutputFormat, output_dir: str, input_b64: str | None = None) -> dict:
    pathlib.Path(output_dir).mkdir(parents=True, exist_ok=True)
    raw = _read_input(text, input_b64)
    markdown_text = normalize_to_markdown(raw, source_format)
    stem = f'converted_document_{uuid4().hex}'
    output_format = output_format.lower()
    if output_format == 'markdown':
        out = pathlib.Path(output_dir) / f'{stem}.md'
        out.write_text(markdown_text, encoding='utf-8')
    elif output_format == 'html':
        out = pathlib.Path(output_dir) / f'{stem}.html'
        html = markdown.markdown(markdown_text, extensions=['tables','fenced_code','toc'])
        out.write_text('<!doctype html><html><head><meta charset="utf-8"><title>Converted</title></head><body>'+html+'</body></html>', encoding='utf-8')
    elif output_format == 'docx':
        out = pathlib.Path(output_dir) / f'{stem}.docx'
        doc = Document()
        style = doc.styles['Normal']
        style.font.name = 'Arial'
        style.font.size = Pt(10)
        for line in markdown_text.splitlines() or ['']:
            if line.startswith('# '): doc.add_heading(line[2:].strip(), level=1)
            elif line.startswith('## '): doc.add_heading(line[3:].strip(), level=2)
            elif line.startswith('### '): doc.add_heading(line[4:].strip(), level=3)
            elif line.strip().startswith('- '): doc.add_paragraph(line.strip()[2:], style='List Bullet')
            else: doc.add_paragraph(line)
        doc.save(out)
    elif output_format == 'pdf':
        out = pathlib.Path(output_dir) / f'{stem}.pdf'
        styles = getSampleStyleSheet()
        story=[]
        for line in markdown_text.splitlines() or ['']:
            txt = line.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
            if line.startswith('# '): story.append(Paragraph(txt[2:].strip(), styles['Heading1']))
            elif line.startswith('## '): story.append(Paragraph(txt[3:].strip(), styles['Heading2']))
            else: story.append(Paragraph(txt or ' ', styles['BodyText']))
            story.append(Spacer(1, 6))
        SimpleDocTemplate(str(out), pagesize=A4).build(story)
    else:
        raise ValueError('output_format must be markdown, html, docx or pdf')
    return {'filename': out.name, 'path': str(out), 'bytes': out.stat().st_size, 'mime': {'markdown':'text/markdown','html':'text/html','docx':'application/vnd.openxmlformats-officedocument.wordprocessingml.document','pdf':'application/pdf'}[output_format]}
