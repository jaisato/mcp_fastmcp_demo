"""El owner y el repo se interpolan en la ruta de la API: tienen que validarse.

Las peticiones llevan `Authorization: Bearer $GITHUB_TOKEN`. Construir la URL
con un f-string permitia que una barra o un '..' en los argumentos apuntaran la
peticion -con esas credenciales- a un endpoint distinto del previsto.
"""

import pytest

from app.common.github_api import InvalidRepositoryRef, _check


@pytest.mark.parametrize(
    ("owner", "repo"),
    [
        ("octocat", "hello-world"),
        ("my-org", "repo.name_1"),
        ("a", "b"),
    ],
)
def test_acepta_identificadores_legitimos(owner, repo):
    assert _check(owner, repo) == (owner, repo)


@pytest.mark.parametrize(
    ("owner", "repo", "porque"),
    [
        ("..", "user", "apuntaba a /user: el perfil privado del dueno del token"),
        ("octocat", "../../user/repos", "listaba los repositorios privados del token"),
        ("octocat", "hello/pulls", "anade un segmento de ruta no previsto"),
        ("octocat", "hello?per_page=100", "inyecta query string"),
        ("octocat", "..", "segmento de subida de directorio"),
        ("", "hello", "owner vacio"),
        ("-octocat", "hello", "GitHub no admite guion inicial"),
    ],
)
def test_rechaza_lo_que_reescribe_la_ruta(owner, repo, porque):
    with pytest.raises(InvalidRepositoryRef):
        _check(owner, repo)
