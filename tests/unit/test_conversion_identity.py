"""Each conversion must preserve previously generated documents."""

from pathlib import Path

import pytest

from app.common.document_converter import convert_document


@pytest.mark.parametrize("output_format", ["markdown", "html", "docx", "pdf"])
def test_conversion_does_not_overwrite_previous_result(tmp_path, output_format):
    first = convert_document("# First", "markdown", output_format, str(tmp_path))
    first_content = Path(first["path"]).read_bytes()
    second = convert_document("# Second", "markdown", output_format, str(tmp_path))
    assert first["filename"] != second["filename"]
    assert Path(first["path"]).read_bytes() == first_content
    assert Path(second["path"]).exists()
