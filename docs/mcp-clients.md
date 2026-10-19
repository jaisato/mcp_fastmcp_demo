# Conectar asistentes IA por MCP

RepoPulse expone un servidor MCP **Streamable HTTP** (stateless) en `/mcp`.

1. Crea una API key con los scopes `mcp` y `read`, y también `write` si el asistente debe generar informes. Hay dos formas:
   - En el panel: *API keys → Nueva API key*.
   - Por CLI: `docker compose run --rm api python -m app.cli create-api-key --email tu@empresa.com --name vscode --scopes read,write,mcp`
2. Configura tu cliente con la URL (`http://localhost:8080/mcp` en local, `https://<dominio>/mcp` en producción) y la cabecera `Authorization: Bearer <key>`.

## VS Code (GitHub Copilot)

`.vscode/mcp.json` (o la configuración de usuario):

```json
{
  "inputs": [
    { "type": "promptString", "id": "repopulse-key", "description": "API key de RepoPulse", "password": true }
  ],
  "servers": {
    "repopulse": {
      "type": "http",
      "url": "http://localhost:8080/mcp",
      "headers": { "Authorization": "Bearer ${input:repopulse-key}" }
    }
  }
}
```

## Claude Desktop / Claude Code

Claude Code:

```bash
claude mcp add --transport http repopulse http://localhost:8080/mcp --header "Authorization: Bearer $RP_KEY"
```

Claude Desktop con un puente local (stdio → HTTP), en `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "repopulse": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8080/mcp", "--header", "Authorization:Bearer ${RP_KEY}"],
      "env": { "RP_KEY": "rp_xxxxxxxx_..." }
    }
  }
}
```

## Cursor

`~/.cursor/mcp.json`:

```json
{ "mcpServers": { "repopulse": { "url": "http://localhost:8080/mcp", "headers": { "Authorization": "Bearer rp_xxxxxxxx_..." } } } }
```

## stdio (sin red)

Para hosts que lanzan procesos locales, con el stack levantado:

```json
{
  "servers": {
    "repopulse-stdio": {
      "type": "stdio",
      "command": "wsl",
      "args": ["-d", "Ubuntu", "--cd", "~/projects/mcp_fastmcp_demo", "docker", "compose", "run", "--rm", "-T", "api", "python", "-m", "app.mcp_servers.composed"]
    }
  }
}
```

En stdio se actúa con identidad de sistema. Úsalo solo en local.

## Qué ofrece

| Tipo | Nombre | Scopes |
|------|--------|--------|
| Tool | `reports_generate_release_notes(repository, base?, head?, formats, wait_seconds)` | write |
| Tool | `reports_generate_weekly_activity(repositories, since?, until?, formats, wait_seconds)` | write |
| Tool | `reports_generate_repo_health(repository, formats, wait_seconds)` | write |
| Tool | `reports_get_status(run_id, wait_seconds)`, `reports_list_recent(limit, kind?)` | read |
| Tool | `github_repo_summary`, `github_repo_latest_commits`, `github_search_repositories`, `github_list_releases`, `github_list_pull_requests`, `github_compare_refs` | read |
| Tool | `docs_convert_document_tool(text, source_format, output_format)` | write |
| Recurso | `repopulse://reports/{run_id}`: informe completo en Markdown | read |
| Prompt | `reports_weekly_status_prompt(repositories)`, `reports_release_announcement_prompt(repository, tag)` | — |

Por HTTP, `mcp` es siempre necesario para abrir el endpoint; la columna indica el scope que exige además cada tool (el mismo que su equivalente REST).

Las tools de generación devuelven `run_id`, `status`, `summary`, `downloads` (URLs firmadas), `resource_uri` y `panel_url`. Si el informe tarda más que `wait_seconds`, consulta después con `reports_get_status`.

Ejemplo de conversación: *"Genera el informe semanal de octo/api y octo/web y redáctame un email para el equipo destacando los riesgos"*. El asistente llama a `reports_generate_weekly_activity`, lee `repopulse://reports/<id>` y redacta el email.
