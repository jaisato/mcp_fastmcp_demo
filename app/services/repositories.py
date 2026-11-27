"""Repositorios registrados (con su política de uso de LLM)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Repository
from app.github.client import GitHubClient
from app.github.validation import parse_full_name
from app.services.audit import audit
from app.services.errors import ConflictError, NotFoundError


async def list_repositories(session: AsyncSession) -> list[Repository]:
    result = await session.execute(select(Repository).order_by(Repository.full_name))
    return list(result.scalars())


async def get_by_full_name(session: AsyncSession, full_name: str) -> Repository | None:
    result = await session.execute(select(Repository).where(Repository.full_name == full_name.lower()))
    return result.scalar_one_or_none()


async def create_repository(
    session: AsyncSession,
    gh: GitHubClient,
    *,
    full_name: str,
    llm_allowed: bool = True,
    actor: str,
    verify: bool = True,
) -> Repository:
    owner, name = parse_full_name(full_name)
    canonical = f"{owner}/{name}"
    if await get_by_full_name(session, canonical):
        raise ConflictError(f"{canonical} ya está registrado")
    default_branch = None
    if verify:
        data = await gh.get_repo(owner, name)  # 404 -> GitHubNotFound
        canonical = str(data.get("full_name") or canonical)
        owner, name = parse_full_name(canonical)
        default_branch = data.get("default_branch")
        # Con un repo renombrado GitHub devuelve el nombre nuevo, que puede estar ya registrado
        # aunque el pedido no lo estuviera: antes acababa en IntegrityError (500) en el flush.
        if await get_by_full_name(session, canonical):
            raise ConflictError(f"{canonical} ya está registrado")
    repo = Repository(
        owner=owner,
        name=name,
        full_name=canonical.lower(),
        default_branch=default_branch,
        llm_allowed=llm_allowed,
    )
    session.add(repo)
    try:
        await session.flush()
    except IntegrityError as exc:  # dos altas simultáneas del mismo repo
        await session.rollback()
        raise ConflictError(f"{canonical} ya está registrado") from exc
    audit(session, actor=actor, action="repository.create", entity="repository", entity_id=repo.id)
    return repo


async def update_repository(
    session: AsyncSession, repo_id: uuid.UUID, *, llm_allowed: bool, actor: str
) -> Repository:
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise NotFoundError("Repositorio no encontrado")
    repo.llm_allowed = llm_allowed
    audit(
        session,
        actor=actor,
        action="repository.update",
        entity="repository",
        entity_id=repo.id,
        details={"llm_allowed": llm_allowed},
    )
    return repo


async def delete_repository(session: AsyncSession, repo_id: uuid.UUID, *, actor: str) -> None:
    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise NotFoundError("Repositorio no encontrado")
    await session.delete(repo)
    audit(session, actor=actor, action="repository.delete", entity="repository", entity_id=repo_id)


async def llm_allowed_for(session: AsyncSession, gh: GitHubClient, full_names: list[str]) -> bool:
    """Política de privacidad para enviar datos a un LLM.

    - Un repo registrado con ``llm_allowed=False`` lo prohíbe, tanto con el nombre pedido como
      con el canónico al que redirige GitHub (repo renombrado o transferido).
    - Un repo privado solo se permite si está registrado con ``llm_allowed=True``.
    """
    for full_name in full_names:
        registered = await get_by_full_name(session, full_name)
        if registered is not None and not registered.llm_allowed:
            return False
        owner, name = parse_full_name(full_name)
        data = await gh.get_repo(owner, name)
        # get_repo sigue la redirección de un nombre antiguo: si el nombre actual está registrado
        # con el LLM prohibido, pedir el informe con el antiguo no puede saltarse esa prohibición.
        canonical = data.get("full_name")
        if canonical and str(canonical).lower() != full_name.lower():
            current = await get_by_full_name(session, str(canonical))
            if current is not None and not current.llm_allowed:
                return False
        if registered is not None:
            continue
        # Solo un "private": false explícito cuenta como público. Una respuesta sin el campo
        # (como el cuerpo de una redirección que se tomó por el repositorio) no debe abrir la
        # puerta a mandar un repo privado al LLM.
        if data.get("private") is not False:
            return False
    return True
