"""Validación de identificadores que se interpolan en rutas de la API de GitHub.

Las peticiones llevan ``Authorization: Bearer <token>``. Si owner/repo/ref se
interpolaran sin validar, una barra o un '..' reescribiría la ruta y el
servidor prestaría sus credenciales a un endpoint no previsto (p. ej. owner
'..' + repo 'user' -> https://api.github.com/user). Validar es suficiente y
mejor que escapar: los caracteres legales de GitHub no incluyen ninguno con
significado en una URL (salvo '/' en refs, que se trata aparte).
"""

from __future__ import annotations

import re
from urllib.parse import quote

# Usuario/organización: 1-39 alfanuméricos o guiones, sin guion inicial/final.
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
# Repositorio: alfanuméricos, punto, guion y guion bajo, hasta 100.
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# Ref git (tag/rama/sha): subconjunto seguro de git-check-ref-format.
_REF_RE = re.compile(r"^[A-Za-z0-9._/+-]{1,200}$")


class InvalidRepositoryRef(ValueError):
    """El owner, el repo o la ref no son un identificador válido de GitHub."""


def check_repo(owner: str, repo: str) -> tuple[str, str]:
    if not _OWNER_RE.match(owner or ""):
        raise InvalidRepositoryRef(f"owner no valido: {owner!r}")
    if not _REPO_RE.match(repo or "") or repo in {".", ".."}:
        raise InvalidRepositoryRef(f"repo no valido: {repo!r}")
    return owner, repo


def check_ref(ref: str) -> str:
    """Valida una ref git; admite '/' (ramas tipo feature/x) pero no '..' ni segmentos vacíos."""
    if (
        not _REF_RE.match(ref or "")
        or ".." in ref
        or ref.startswith(("/", "-", "."))
        or ref.endswith(("/", ".", ".lock"))
        or "//" in ref
    ):
        raise InvalidRepositoryRef(f"ref no valida: {ref!r}")
    return ref


def quote_ref(ref: str) -> str:
    return quote(check_ref(ref), safe="/")


def parse_full_name(full_name: str) -> tuple[str, str]:
    """'owner/repo' -> (owner, repo) validados."""
    parts = (full_name or "").strip().split("/")
    if len(parts) != 2:
        raise InvalidRepositoryRef(f"se esperaba 'owner/repo': {full_name!r}")
    return check_repo(parts[0], parts[1])
