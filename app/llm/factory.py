from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.providers import AnthropicProvider, AzureOpenAIProvider, FakeProvider, OpenAIProvider


class LLMConfigError(RuntimeError):
    pass


def _secret(value: object) -> str | None:
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if getter else value
    return str(raw) if raw else None


def build_llm_provider(settings: Settings) -> LLMProvider | None:
    """Devuelve el proveedor configurado, o None si LLM_PROVIDER=none."""
    name = settings.llm_provider
    if name == "none":
        return None
    if name == "fake":
        return FakeProvider()
    if name == "openai":
        key = _secret(settings.openai_api_key)
        if not key or not settings.llm_model:
            raise LLMConfigError("LLM_PROVIDER=openai requiere OPENAI_API_KEY y LLM_MODEL")
        return OpenAIProvider(
            api_key=key,
            model=settings.llm_model,
            base_url=settings.openai_base_url,
            timeout=settings.llm_timeout_seconds,
        )
    if name == "azure_openai":
        key = _secret(settings.azure_openai_api_key)
        deployment = settings.azure_openai_deployment or settings.llm_model
        if not key or not settings.azure_openai_endpoint or not deployment:
            raise LLMConfigError(
                "LLM_PROVIDER=azure_openai requiere AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY "
                "y AZURE_OPENAI_DEPLOYMENT"
            )
        return AzureOpenAIProvider(
            endpoint=settings.azure_openai_endpoint,
            api_key=key,
            deployment=deployment,
            api_version=settings.azure_openai_api_version,
            timeout=settings.llm_timeout_seconds,
        )
    if name == "anthropic":
        key = _secret(settings.anthropic_api_key)
        if not key or not settings.llm_model:
            raise LLMConfigError("LLM_PROVIDER=anthropic requiere ANTHROPIC_API_KEY y LLM_MODEL")
        return AnthropicProvider(api_key=key, model=settings.llm_model, timeout=settings.llm_timeout_seconds)
    raise LLMConfigError(f"Proveedor LLM desconocido: {name}")  # pragma: no cover
