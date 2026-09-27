"""El gateway no debe responder 200 cuando la herramienta MCP ha fallado."""
from fastapi.testclient import TestClient

import app.api as api

client = TestClient(api.app)


def test_error_de_herramienta_es_502(monkeypatch):
    monkeypatch.setattr(api, 'call_tool_sync', lambda *a: {'is_error': True, 'content': ['404 Not Found']})
    r = client.post('/github/repo-summary', json={'owner': 'octocat', 'repo': 'nope'})
    assert r.status_code == 502
    assert '404' in r.json()['detail']


def test_exito_se_devuelve(monkeypatch):
    monkeypatch.setattr(api, 'call_tool_sync', lambda *a: {'is_error': False, 'content': ['{"full_name": "a/b"}']})
    r = client.post('/github/repo-summary', json={'owner': 'a', 'repo': 'b'})
    assert r.status_code == 200


def test_entrada_invalida_no_arranca_subproceso(monkeypatch):
    def boom(*a):
        raise AssertionError('no deberia invocarse')
    monkeypatch.setattr(api, 'call_tool_sync', boom)
    assert client.post('/github/repo-summary', json={'owner': '..', 'repo': 'user'}).status_code == 422
    for repo in ('.', '..', 'a/b', ''):
        assert client.post('/github/repo-summary', json={'owner': 'octocat', 'repo': repo}).status_code == 422
    assert client.post('/github/search', json={'query': 'x', 'limit': 10_000}).status_code == 422
    assert client.post('/documents/convert', json={'text': 'x', 'output_format': 'exe'}).status_code == 422


def test_convert_error_es_502(monkeypatch):
    monkeypatch.setattr(api, 'call_tool_sync', lambda *a: {'is_error': True, 'content': ['boom']})
    assert client.post('/documents/convert', json={'text': 'x', 'output_format': 'pdf'}).status_code == 502
