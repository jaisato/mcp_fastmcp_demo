"""Configuración de canales de entrega (validación, cifrado en reposo y redacción)."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, TypeAdapter, field_validator

from app.auth.security import SecretBox
from app.github.validation import check_ref, parse_full_name
from app.reports.models import OutputFormat

_EMAIL_RE = re.compile(r"^[^@\s<>,;]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$")


def _pdf_only() -> list[OutputFormat]:
    return ["pdf"]


_SECRET_FIELDS: dict[str, tuple[str, ...]] = {"webhook": ("url", "secret"), "slack": ("webhook_url",)}


class WebhookChannel(BaseModel):
    type: Literal["webhook"] = "webhook"
    url: str = Field(description="Endpoint HTTPS que recibirá un POST JSON firmado")
    secret: str | None = Field(
        default=None, description="Secreto HMAC-SHA256 (cabecera X-RepoPulse-Signature)"
    )

    @field_validator("url")
    @classmethod
    def _v_url(cls, value: str) -> str:
        # Sin excepción para valores "enc:...": los validadores solo ven texto plano
        # (decrypt_channel descifra antes de validar). Aceptarlos dejaba que la API
        # guardara cualquier "enc:..." sin validar, que encrypt_channels además
        # guardaba tal cual si empezaba por "enc:v1:", y el error aparecía en la entrega.
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise ValueError("La URL del webhook debe ser http(s) y absoluta")
        if parts.username or parts.password:
            raise ValueError("La URL del webhook no puede incluir credenciales")
        _ = parts.port  # ValueError si el puerto no es un número: aquí, al guardar, y no al entregar
        return value


class SlackChannel(BaseModel):
    type: Literal["slack"] = "slack"
    webhook_url: str = Field(description="Incoming webhook de Slack (https://hooks.slack.com/...)")

    @field_validator("webhook_url")
    @classmethod
    def _v_url(cls, value: str) -> str:
        parts = urlsplit(value)
        # parts.port también lanza si el puerto no es un número: aquí, al guardar, y no al entregar.
        if parts.scheme != "https" or parts.hostname != "hooks.slack.com" or parts.port not in (None, 443):
            raise ValueError("El webhook de Slack debe ser https://hooks.slack.com/...")
        return value


class EmailChannel(BaseModel):
    type: Literal["email"] = "email"
    to: list[str] = Field(min_length=1, max_length=20)
    attach: list[OutputFormat] = Field(default_factory=_pdf_only)

    @field_validator("to")
    @classmethod
    def _v_to(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        bad = [v for v in cleaned if not _EMAIL_RE.match(v)]
        if bad or not cleaned:
            raise ValueError(f"Emails no válidos: {bad}")
        return cleaned


class GitHubIssueChannel(BaseModel):
    type: Literal["github_issue"] = "github_issue"
    repository: str
    issue_number: int = Field(gt=0)

    @field_validator("repository")
    @classmethod
    def _v_repo(cls, value: str) -> str:
        owner, repo = parse_full_name(value)
        return f"{owner}/{repo}"


class GitHubReleaseChannel(BaseModel):
    type: Literal["github_release"] = "github_release"
    repository: str
    tag: str
    formats: list[OutputFormat] = Field(default_factory=_pdf_only)

    @field_validator("repository")
    @classmethod
    def _v_repo(cls, value: str) -> str:
        owner, repo = parse_full_name(value)
        return f"{owner}/{repo}"

    @field_validator("tag")
    @classmethod
    def _v_tag(cls, value: str) -> str:
        return check_ref(value)


Channel = Annotated[
    WebhookChannel | SlackChannel | EmailChannel | GitHubIssueChannel | GitHubReleaseChannel,
    Field(discriminator="type"),
]
_CHANNELS = TypeAdapter(list[Channel])


def parse_channels(raw: list[dict[str, Any]]) -> list[Channel]:
    return _CHANNELS.validate_python(raw)


def encrypt_channels(channels: list[Channel], box: SecretBox) -> list[dict[str, Any]]:
    stored: list[dict[str, Any]] = []
    for channel in channels:
        data = channel.model_dump()
        for key in _SECRET_FIELDS.get(channel.type, ()):
            value = data.get(key)
            # Siempre se cifra: lo que llega aquí es entrada validada en texto plano.
            # Saltarse los valores que "parecían" cifrados guardaba tal cual un
            # secreto "enc:v1:..." enviado por el cliente, que luego no se podía
            # descifrar al entregar.
            if value:
                data[key] = box.encrypt(value)
        stored.append(data)
    return stored


def decrypt_channel(data: dict[str, Any], box: SecretBox) -> Channel:
    plain = dict(data)
    for key in _SECRET_FIELDS.get(str(plain.get("type")), ()):
        if plain.get(key):
            plain[key] = box.decrypt(plain[key])
    return _CHANNELS.validate_python([plain])[0]


def describe_channel(data: dict[str, Any], box: SecretBox | None = None) -> str:
    """Descripción sin secretos para UI, logs y tabla de entregas."""
    kind = data.get("type")
    if kind == "webhook":
        url = data.get("url", "")
        if box is not None and url:
            try:
                url = box.decrypt(url)
            except ValueError:
                url = ""
        try:
            host = urlsplit(url).hostname
        except ValueError:  # URL guardada mal formada; el texto del error lleva trozos de ella
            host = None
        return f"webhook → {host or '?'}"
    if kind == "slack":
        return "slack → hooks.slack.com"
    if kind == "email":
        to = data.get("to") or []
        return f"email → {', '.join(to[:3])}{'…' if len(to) > 3 else ''}"
    if kind == "github_issue":
        return f"github → {data.get('repository')}#{data.get('issue_number')}"
    if kind == "github_release":
        return f"github release → {data.get('repository')}@{data.get('tag')}"
    return str(kind)
