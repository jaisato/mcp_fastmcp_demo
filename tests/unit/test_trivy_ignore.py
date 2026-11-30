"""La lista de falsos positivos del escáner de secretos de Trivy (.trivyignore.yaml) describe lo que hay."""

from __future__ import annotations

import re
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SITE_PACKAGES = "/opt/venv/lib/python3.12/site-packages/"  # el venv de la imagen runtime (Dockerfile)
LITERAL = '"type": "service_account"'  # lo que busca la regla gcp-service-account


def _ignored_paths() -> list[str]:
    text = (ROOT / ".trivyignore.yaml").read_text(encoding="utf-8")
    return re.findall(r'^\s+- "([^"]+)"$', text, flags=re.MULTILINE)


def test_trivy_is_told_to_load_the_yaml_ignore_file():
    # Trivy solo busca .trivyignore por su cuenta; el YAML, que es el que admite rutas, se lo indica trivy.yaml.
    assert "ignorefile: .trivyignore.yaml" in (ROOT / "trivy.yaml").read_text(encoding="utf-8").splitlines()


def test_ignored_paths_are_exactly_the_sdk_files_with_the_docstring():
    spec = find_spec("anthropic")
    assert spec is not None and spec.origin is not None
    package = Path(spec.origin).parent
    site_packages = package.parent
    ignored = _ignored_paths()
    assert ignored
    sources = set()
    for path in ignored:
        assert path.startswith(SITE_PACKAGES + "anthropic/"), path
        relative = Path(path.removeprefix(SITE_PACKAGES))
        if relative.suffix == ".pyc":  # __pycache__/agents.cpython-312.pyc -> agents.py
            relative = relative.parent.parent / (relative.name.split(".")[0] + ".py")
        text = (site_packages / relative).read_text(encoding="utf-8")
        # Es la frase de la documentación del SDK, no una cuenta de servicio: ni clave ni el resto de sus campos.
        assert LITERAL in text, path
        assert "private_key" not in text and "PRIVATE KEY" not in text, path
        sources.add(relative.as_posix())
    with_literal = {
        p.relative_to(site_packages).as_posix()
        for p in package.rglob("*.py")
        if LITERAL in p.read_text(encoding="utf-8")
    }
    # Si una versión nueva del SDK repite la frase en otro fichero (o deja de hacerlo), la lista se actualiza:
    # Trivy fallaría en el job «Imagen runtime» con cada fichero que no esté en ella.
    assert sources == with_literal
