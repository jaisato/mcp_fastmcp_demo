# ADR 0002: MCP en proceso, Streamable HTTP stateless y auth con API keys

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

Los clientes MCP (VS Code, Claude, Cursor) necesitan un endpoint remoto autenticado. El transporte stdio por petición era caro y no servía para uso remoto.

## Decisión

Los servidores FastMCP se componen con `mount` y namespaces (`github_`, `docs_`, `reports_`) y se sirven en `/mcp` con `stateless_http=True` dentro de la app FastAPI. Un `TokenVerifier` valida el Bearer contra `api_keys` (scope `mcp`). stdio se mantiene para uso local.

## Consecuencias

Sin sticky sessions: la API escala horizontalmente tras cualquier balanceador. Las notificaciones iniciadas por el servidor quedan fuera. OAuth 2.1 (spec MCP) queda como evolución (F8).
