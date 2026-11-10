"""Abstracción de proveedores LLM (sin frameworks intermedios)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    # Por qué la respuesta no sirve aunque la llamada funcionó (y se facturó):
    # cortada por el límite de tokens o rechazada por el modelo. None si terminó
    # con normalidad.
    incomplete: str | None = None


class LLMError(RuntimeError):
    pass


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(self, *, system: str, user: str, max_tokens: int) -> LLMResult: ...
