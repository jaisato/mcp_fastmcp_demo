"""Implementaciones de proveedores: OpenAI, Azure OpenAI, Anthropic y fake.

``http_client`` permite inyectar un cliente HTTP (los SDK usan ``httpx2``) en tests.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.llm.base import LLMError, LLMResult

# Finales de respuesta que dejan un texto inservible como resumen. Un resumen
# cortado a media viñeta (el pensamiento de los modelos que piensan por defecto
# también cuenta para max_tokens) o la negativa del modelo se publicaban como si
# fueran el resumen; con esto se usa el resumen determinista.
_ANTHROPIC_INCOMPLETE = {
    "max_tokens": "cortada por el límite de tokens (max_tokens)",
    "model_context_window_exceeded": "cortada por la ventana de contexto",
    "refusal": "rechazada por el modelo (refusal)",
}
_OPENAI_INCOMPLETE = {
    "length": "cortada por el límite de tokens (length)",
    "content_filter": "bloqueada por el filtro de contenido (content_filter)",
}


class FakeProvider:
    """Determinista y sin red: para tests, desarrollo offline y demos."""

    name = "fake"

    def __init__(self, model: str = "fake-summarizer") -> None:
        self.model = model

    async def complete(self, *, system: str, user: str, max_tokens: int) -> LLMResult:
        digest = hashlib.sha256(user.encode()).hexdigest()[:8]
        facts: dict[str, object] = {}
        start, end = user.find("<data>"), user.find("</data>")
        if start != -1 and end != -1:
            try:
                facts = json.loads(user[start + len("<data>") : end])
            except json.JSONDecodeError:
                facts = {}
        title = str(facts.get("title") or "el informe")
        text = (
            f"- Resumen automático (modo demo) de {title}.\n"
            f"- Este texto lo genera el proveedor `fake` (huella {digest}); configura LLM_PROVIDER "
            "para obtener un resumen real."
        )
        return LLMResult(
            text=text, model=self.model, input_tokens=len(user) // 4, output_tokens=len(text) // 4
        )


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 60.0,
        http_client: Any = None,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self._client: Any = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or None,
            timeout=timeout,
            max_retries=2,
            http_client=http_client,
        )

    async def complete(self, *, system: str, user: str, max_tokens: int) -> LLMResult:
        try:
            resp = await self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_completion_tokens=max_tokens,
            )
        except Exception as exc:  # los SDK lanzan jerarquías propias
            raise LLMError(f"{self.name}: {exc}") from exc
        choice = resp.choices[0] if resp.choices else None
        text = (choice.message.content or "") if choice else ""
        usage = resp.usage
        return LLMResult(
            text=text,
            model=resp.model or self.model,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            incomplete=_OPENAI_INCOMPLETE.get(getattr(choice, "finish_reason", None) or ""),
        )


class AzureOpenAIProvider(OpenAIProvider):
    name = "azure_openai"

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        deployment: str,
        api_version: str,
        timeout: float = 60.0,
        http_client: Any = None,
    ) -> None:
        from openai import AsyncAzureOpenAI

        self.model = deployment
        self._client = AsyncAzureOpenAI(
            azure_endpoint=endpoint,
            api_key=api_key,
            api_version=api_version,
            azure_deployment=deployment,
            timeout=timeout,
            max_retries=2,
            http_client=http_client,
        )


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, *, api_key: str, model: str, timeout: float = 60.0, http_client: Any = None) -> None:
        from anthropic import AsyncAnthropic

        self.model = model
        self._client: Any = AsyncAnthropic(
            api_key=api_key, timeout=timeout, max_retries=2, http_client=http_client
        )

    async def complete(self, *, system: str, user: str, max_tokens: int) -> LLMResult:
        try:
            resp = await self._client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except Exception as exc:
            raise LLMError(f"{self.name}: {exc}") from exc
        # Solo los bloques de texto: con los modelos que piensan por defecto la
        # respuesta puede empezar por bloques "thinking".
        text = "".join(block.text for block in resp.content if getattr(block, "type", None) == "text")
        return LLMResult(
            text=text,
            model=resp.model or self.model,
            input_tokens=resp.usage.input_tokens if resp.usage else 0,
            output_tokens=resp.usage.output_tokens if resp.usage else 0,
            incomplete=_ANTHROPIC_INCOMPLETE.get(resp.stop_reason or ""),
        )
