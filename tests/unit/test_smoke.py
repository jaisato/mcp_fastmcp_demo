from app.common.document_converter import convert_document


def test_convert_markdown(tmp_path):
    res = convert_document("# Title", "markdown", "html", str(tmp_path))
    assert res["filename"].endswith(".html")
    assert res["bytes"] > 0
