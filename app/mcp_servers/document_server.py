from __future__ import annotations
import json
from fastmcp import FastMCP
from app.common.document_converter import convert_document

mcp = FastMCP('document-converter-fastmcp')

@mcp.tool
def convert_document_tool(text: str, source_format: str = 'markdown', output_format: str = 'pdf') -> str:
    """Convert Markdown/HTML/text to markdown, HTML, DOCX or PDF. Returns output metadata as JSON."""
    return json.dumps(convert_document(text, source_format, output_format, '/data/out'), ensure_ascii=False)

if __name__ == '__main__':
    mcp.run(transport='stdio')
