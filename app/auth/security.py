"""Primitivas de seguridad: API keys, contraseñas, scopes y cifrado de secretos."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

API_KEY_PREFIX = "rp"
SCOPES: dict[str, str] = {
    "read": "Leer informes, repositorios y programaciones",
    "write": "Crear informes, repositorios y programaciones",
    "mcp": "Usar el endpoint MCP remoto",
    "admin": "Administración (usuarios y API keys); implica todos los scopes",
}
ROLES = ("admin", "editor", "viewer")
ROLE_SCOPES: dict[str, set[str]] = {
    "admin": {"admin", "read", "write", "mcp"},
    "editor": {"read", "write", "mcp"},
    "viewer": {"read"},
}

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


@dataclass(frozen=True)
class GeneratedKey:
    token: str
    prefix: str
    key_hash: str


def hash_api_key(token: str) -> str:
    # KDF determinista con salida fija de 32 bytes (64 hex, cabe en String(64)).
    return hashlib.scrypt(
        token.encode(),
        salt=b"repopulse-api-key-v1",
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def generate_api_key() -> GeneratedKey:
    prefix = secrets.token_hex(4)
    token = f"{API_KEY_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}"
    return GeneratedKey(token=token, prefix=prefix, key_hash=hash_api_key(token))


def parse_api_key(token: str) -> str | None:
    """Devuelve el prefijo si el token tiene el formato esperado."""
    parts = (token or "").split("_", 2)
    if len(parts) != 3 or parts[0] != API_KEY_PREFIX or len(parts[1]) != 8 or len(parts[2]) < 20:
        return None
    return parts[1]


def api_key_matches(token: str, key_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(token), key_hash)


def normalize_scopes(scopes: Iterable[str]) -> list[str]:
    scopes = set(scopes)
    unknown = scopes - set(SCOPES)
    if unknown:
        raise ValueError(f"Scopes desconocidos: {', '.join(sorted(unknown))}")
    return sorted(scopes)


def has_scopes(granted: Iterable[str], required: Iterable[str]) -> bool:
    granted_set = set(granted)
    return "admin" in granted_set or set(required) <= granted_set


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID | None
    email: str
    role: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    api_key_id: uuid.UUID | None = None
    via: str = "api_key"

    @property
    def actor(self) -> str:
        if self.api_key_id:
            return f"api_key:{self.api_key_id}"
        if self.user_id:
            return f"user:{self.user_id}"
        return self.via

    @property
    def is_admin(self) -> bool:
        return "admin" in self.scopes

    def can(self, *required: str) -> bool:
        return has_scopes(self.scopes, set(required))


SYSTEM_PRINCIPAL = Principal(
    user_id=None, email="system@repopulse", role="admin", scopes=frozenset({"admin"}), via="system"
)


class SecretBox:
    """Cifrado simétrico (Fernet) para secretos de canales guardados en BD."""

    PREFIX = "enc:v1:"

    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self.PREFIX + self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        if not value.startswith(self.PREFIX):
            return value
        try:
            return self._fernet.decrypt(value[len(self.PREFIX) :].encode()).decode()
        except InvalidToken as exc:
            raise ValueError("No se pudo descifrar el secreto (¿cambió FERNET_KEY/SECRET_KEY?)") from exc

    def is_encrypted(self, value: str) -> bool:
        return value.startswith(self.PREFIX)
