"""Usuarios y API keys."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import (
    ROLE_SCOPES,
    ROLES,
    GeneratedKey,
    Principal,
    api_key_matches,
    generate_api_key,
    hash_password,
    normalize_scopes,
    parse_api_key,
    verify_password,
)
from app.db.models import ApiKey, User
from app.services.audit import audit
from app.services.errors import ConflictError, NotFoundError, ValidationFailed


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    result = await session.execute(select(User).where(User.email == email.strip().lower()))
    return result.scalar_one_or_none()


async def create_user(
    session: AsyncSession, *, email: str, password: str, role: str = "viewer", actor: str = "system"
) -> User:
    email = email.strip().lower()
    if "@" not in email or len(email) > 254:
        raise ValidationFailed("Email no válido")
    if len(password) < 10:
        raise ValidationFailed("La contraseña debe tener al menos 10 caracteres")
    if role not in ROLES:
        raise ValidationFailed(f"Rol no válido: {role}")
    if await get_user_by_email(session, email):
        raise ConflictError("Ya existe un usuario con ese email")
    user = User(email=email, password_hash=hash_password(password), role=role)
    session.add(user)
    await session.flush()
    audit(
        session, actor=actor, action="user.create", entity="user", entity_id=user.id, details={"role": role}
    )
    return user


async def authenticate_user(session: AsyncSession, email: str, password: str) -> User | None:
    user = await get_user_by_email(session, email)
    if user is None or not user.is_active or not verify_password(user.password_hash, password):
        return None
    user.last_login_at = _now()
    return user


def principal_for_user(user: User) -> Principal:
    return Principal(
        user_id=user.id,
        email=user.email,
        role=user.role,
        scopes=frozenset(ROLE_SCOPES.get(user.role, set())),
        via="session",
    )


async def create_api_key(
    session: AsyncSession,
    *,
    user: User,
    name: str,
    scopes: list[str],
    expires_at: datetime | None = None,
    actor: str = "system",
) -> tuple[ApiKey, GeneratedKey]:
    normalized = normalize_scopes(scopes)
    allowed = ROLE_SCOPES.get(user.role, set())
    if not set(normalized) <= allowed:
        raise ValidationFailed(
            f"El rol '{user.role}' no permite los scopes {sorted(set(normalized) - allowed)}"
        )
    if not name.strip():
        raise ValidationFailed("El nombre es obligatorio")
    generated = generate_api_key()
    key = ApiKey(
        user_id=user.id,
        name=name.strip()[:100],
        prefix=generated.prefix,
        key_hash=generated.key_hash,
        scopes=normalized,
        expires_at=expires_at,
    )
    session.add(key)
    await session.flush()
    audit(
        session,
        actor=actor,
        action="api_key.create",
        entity="api_key",
        entity_id=key.id,
        details={"user": user.email, "scopes": normalized},
    )
    return key, generated


async def list_api_keys(session: AsyncSession) -> list[ApiKey]:
    result = await session.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
    return list(result.scalars().unique())


async def revoke_api_key(session: AsyncSession, key_id: uuid.UUID, *, actor: str) -> ApiKey:
    key = await session.get(ApiKey, key_id)
    if key is None:
        raise NotFoundError("API key no encontrada")
    if key.revoked_at is None:
        key.revoked_at = _now()
        audit(session, actor=actor, action="api_key.revoke", entity="api_key", entity_id=key.id)
    return key


async def principal_for_token(session: AsyncSession, token: str) -> Principal | None:
    prefix = parse_api_key(token)
    if prefix is None:
        return None
    result = await session.execute(select(ApiKey).where(ApiKey.prefix == prefix))
    key = result.unique().scalar_one_or_none()
    if key is None or not api_key_matches(token, key.key_hash):
        return None
    now = _now()
    expires = _aware(key.expires_at)
    if key.revoked_at is not None or (expires is not None and expires <= now):
        return None
    if not key.user.is_active:
        return None
    last_used = _aware(key.last_used_at)
    if last_used is None or (now - last_used).total_seconds() > 60:
        key.last_used_at = now
        await session.commit()
    effective = set(key.scopes) & ROLE_SCOPES.get(key.user.role, set())
    return Principal(
        user_id=key.user_id,
        email=key.user.email,
        role=key.user.role,
        scopes=frozenset(effective),
        api_key_id=key.id,
        via="api_key",
    )
