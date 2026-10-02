# ADR 0006: LLM mediante SDKs oficiales, con guardrails y fallback determinista

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

Se quería un resumen ejecutivo por LLM desde el inicio, configurable entre OpenAI, Azure OpenAI y Anthropic. Los datos de GitHub pueden contener prompt injection y los repos privados no deben salir sin permiso.

## Decisión

Interfaz mínima `LLMProvider` con implementaciones sobre los SDKs oficiales (sin frameworks intermedios) y un proveedor `fake` determinista. Los datos van delimitados en `<data>`, el modelo no tiene tools y la salida se sanea (sin HTML, imágenes, código ni enlaces fuera de github.com). Caché por hash, presupuesto diario de tokens y fallback determinista ante cualquier fallo. Los repos privados solo se envían si están registrados con `llm_allowed=true`.

## Consecuencias

El informe nunca falla por culpa del LLM. Coste y privacidad acotados. El resumen se marca como generado con IA.
