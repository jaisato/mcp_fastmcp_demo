# RepoPulse

Informes de ingeniería automáticos a partir de GitHub, disponibles para asistentes IA (MCP), integraciones (API REST), personas (panel web) y procesos programados.

| Informe | Qué responde | Contenido |
|---------|--------------|-----------|
| **Release notes** | ¿Qué cambia entre dos versiones? | Commits agrupados por Conventional Commits, cambios incompatibles, PRs, contribuidores y diff (+/-) |
| **Actividad semanal** | ¿Qué ha hecho el equipo esta semana? | Commits, PRs abiertos/mergeados, tiempo hasta merge, issues, releases y PRs estancados (1..N repos) |
| **Salud del repositorio** | ¿Está sano este proyecto? | Score 0-100 explicado (actividad, releases, issues, flujo de PRs, bus factor, comunidad, CI) y recomendaciones |

Todos los informes incluyen un **resumen ejecutivo generado por un LLM** (OpenAI, Azure OpenAI o Anthropic) con guardrails y fallback determinista. Se exportan a **PDF, DOCX, HTML y Markdown** y se entregan por **webhook firmado, Slack, email o GitHub** (comentario en issue o asset de una release).

> Nació como demo de dos servidores FastMCP (GitHub y conversor de documentos). Esos servidores y sus endpoints REST se mantienen por compatibilidad (marcados como *deprecated*).

## Arquitectura

```mermaid
flowchart LR
  AI[Asistentes IA] -->|MCP /mcp| API
  U[Panel web] --> API
  INT[Integraciones] -->|REST /api/v1| API
  subgraph Docker Compose
    API[api: FastAPI + FastMCP] --> PG[(Postgres)]
    API --> RD[(Valkey)]
    SC[scheduler] --> PG
    SC --> RD
    RD --> WK[worker: Taskiq]
    WK --> PG
  end
  WK --> GH[GitHub API]
  WK --> LLM[LLM]
  WK --> S3[(S3 / RustFS)]
  WK --> CH[Webhook · Slack · Email · GitHub]
```

Es un monolito modular: una sola imagen con tres procesos (`api`, `worker`, `scheduler`). REST, MCP y el panel son adaptadores finos sobre una capa de servicios común. Detalle en [docs/architecture.md](docs/architecture.md) y decisiones en [docs/adr/](docs/adr/).

| Pieza | Tecnología |
|-------|------------|
| API, panel y MCP | FastAPI, Jinja2 + HTMX + Pico.css, FastMCP 3 (Streamable HTTP stateless) |
| Datos | Postgres 19 (SQLAlchemy 2 async + Alembic), Valkey (cola, caché ETag, rate limit) |
| Jobs | Taskiq (cola en Redis) y un scheduler propio con cron + `pg_advisory_lock` |
| Render | Jinja → Markdown → HTML saneado (nh3) → PDF (WeasyPrint) y DOCX (pandoc) |
| Ficheros | S3-compatible: RustFS en local, S3 gestionado en producción (URLs firmadas) |
| Calidad | uv, ruff, mypy, pytest (+ hypothesis, respx, syrupy, moto) y cobertura ≥ 85 % |

## Puesta en marcha local (WSL2 + Docker)

Requisitos: Ubuntu en WSL2 con Docker (Docker Desktop con integración WSL o Docker Engine nativo) y `make`. **Clona el repo desde la terminal de Ubuntu dentro de `~/`** (no en `/mnt/c`) para tener finales de línea LF y recarga en caliente rápida. Guía completa en [docs/local-dev.md](docs/local-dev.md).

```bash
git clone https://github.com/jaisato/mcp_fastmcp_demo.git ~/projects/mcp_fastmcp_demo
cd ~/projects/mcp_fastmcp_demo
make bootstrap   # build, migraciones, admin de desarrollo y una API key (se imprime)
make up          # api (recarga en caliente) + worker + scheduler + Postgres + Valkey + RustFS + Mailpit
```

| URL | Qué es |
|-----|--------|
| http://localhost:8080 | Panel web (`admin@example.com` / `admin12345`) |
| http://localhost:8080/docs | OpenAPI / Swagger |
| http://localhost:8080/mcp | Endpoint MCP (Bearer = API key con scope `mcp`) |
| http://localhost:8025 | Mailpit (emails enviados) |
| http://localhost:9001 | Consola de RustFS (`repopulse` / `repopulse-dev-secret`) |

Todos los puertos (también Postgres, Valkey, RustFS y Mailpit) se publican solo en `127.0.0.1` del host, porque el stack usa credenciales de desarrollo. `BIND_ADDRESS=0.0.0.0` en `.env` los expone en todas las interfaces: úsalo solo en una red de confianza (detalle en [docs/local-dev.md](docs/local-dev.md#3-servicios-y-puertos)).

Pon tus secretos locales en `.env` (no versionado): `GITHUB_TOKEN` (recomendado, sube el límite de 60 a 5000 peticiones/h) y, para resúmenes reales, `LLM_PROVIDER`, `LLM_MODEL` y la API key del proveedor. Por defecto se usa `LLM_PROVIDER=fake`, un proveedor determinista sin red.

`make help` lista todas las tareas: `logs`, `shell`, `migrate`, `makemigration m="..."`, `seed`, `fmt`, `lint`, `typecheck`, `test`, `cov`, `test-integration`, `test-e2e`, `check`, `mcp-stdio`, `mcp-inspector`, `image`…

## Uso rápido

```bash
export RP_KEY=rp_xxxxxxxx_...   # la imprime `make bootstrap` / `make seed`

# Informe semanal de dos repos, esperando hasta 60 s
curl -s -X POST "http://localhost:8080/api/v1/reports/weekly-activity?wait=60" \
  -H "Authorization: Bearer $RP_KEY" -H 'Content-Type: application/json' \
  -d '{"repositories":["modelcontextprotocol/python-sdk","modelcontextprotocol/typescript-sdk"],"formats":["pdf","markdown"]}'

# Release notes: por defecto, release anterior → rama principal
curl -s -X POST "http://localhost:8080/api/v1/reports/release-notes?wait=60" \
  -H "Authorization: Bearer $RP_KEY" -H 'Content-Type: application/json' \
  -d '{"repository":"modelcontextprotocol/python-sdk"}'

# Descargar el PDF (redirige a una URL firmada temporal)
curl -L -o informe.pdf -H "Authorization: Bearer $RP_KEY" \
  "http://localhost:8080/api/v1/reports/<run_id>/artifacts/pdf"

# Programar el informe semanal los lunes a las 8:00 (Madrid) con entrega por Slack y email
curl -s -X POST http://localhost:8080/api/v1/schedules -H "Authorization: Bearer $RP_KEY" \
  -H 'Content-Type: application/json' -d '{
    "name":"Semanal equipo","kind":"weekly_activity","params":{"repositories":["octo/app"]},
    "cron":"0 8 * * 1","timezone":"Europe/Madrid","formats":["pdf"],
    "channels":[{"type":"slack","webhook_url":"https://hooks.slack.com/services/..."},
                {"type":"email","to":["equipo@example.com"],"attach":["pdf"]}]}'
```

Endpoints v1: `POST /api/v1/reports/{release-notes|weekly-activity|repo-health}` (acepta `?wait=` e `Idempotency-Key`), `GET /api/v1/reports[/{id}[/markdown|/artifacts/{fmt}]]`, CRUD de `/api/v1/repositories` y `/api/v1/schedules` (+ `/preview` y `/{id}/run`), `/api/v1/api-keys` (admin), `/api/v1/me`, `/health` y `/ready`.

### Desde un asistente IA (MCP)

Añade el servidor remoto en tu cliente MCP (VS Code, Claude, Cursor…). Hay ejemplos para cada uno en [docs/mcp-clients.md](docs/mcp-clients.md):

```json
{ "servers": { "repopulse": { "type": "http", "url": "http://localhost:8080/mcp",
  "headers": { "Authorization": "Bearer ${input:repopulse-key}" } } } }
```

Tools disponibles: `reports_generate_release_notes`, `reports_generate_weekly_activity`, `reports_generate_repo_health`, `reports_get_status`, `reports_list_recent`, `github_*` (resumen, commits, releases, PRs, comparar refs y búsqueda) y `docs_convert_document_tool`. El recurso `repopulse://reports/{run_id}` devuelve el informe en Markdown, y hay dos prompts: `weekly_status_prompt` y `release_announcement_prompt`. En local también funciona por stdio: `make mcp-stdio`.

## Seguridad

- Auth con **API keys** (hash SHA-256, prefijo, scopes `read`/`write`/`mcp`/`admin`, caducidad y revocación). Los roles (`admin`, `editor`, `viewer`) limitan los scopes efectivos. El panel usa sesión firmada con CSRF y un límite de intentos de login.
- Validación estricta de `owner/repo/ref` antes de interpolarlos en la API de GitHub (evita reescribir la ruta con el token del servidor). La paginación nunca sigue enlaces a otros hosts.
- Los datos de GitHub se tratan como **no confiables**:
  - Se escapan en Markdown y el HTML se sanea con nh3.
  - WeasyPrint no puede cargar recursos externos.
  - Pandoc recibe un AST sin imágenes ni contenido raw.
  - El LLM recibe los datos delimitados, no tiene tools, y su salida se sanea.
- Privacidad: los repos privados solo se envían al LLM si están registrados con `llm_allowed=true`.
- Webhooks firmados con HMAC y con protección anti-SSRF (bloqueo de redes privadas). Los secretos de los canales se cifran en BD con Fernet.
- Rate limit por API key, cabeceras de seguridad y CSP. El contenedor corre como no-root, read-only y sin capabilities.
- En local, `compose.yaml` publica todos los puertos solo en `127.0.0.1` (`BIND_ADDRESS`); en producción solo Caddy publica puertos y Postgres/Valkey viven en una red interna.

## Tests y calidad

| Nivel | Comando | Qué cubre |
|-------|---------|-----------|
| Unit + API + MCP + panel | `make test` / `make cov` | Todo el código con SQLite, almacenamiento local y GitHub simulado (respx). Umbral de cobertura del 85 % |
| Integración | `make test-integration` | Migraciones up/down, Postgres, Valkey, S3 (RustFS), `pg_advisory_lock`, `SKIP LOCKED` |
| E2E | `make test-e2e` | Stack completo con GitHub simulado: worker, URLs firmadas, webhook, email (Mailpit) y MCP remoto |
| Live (nightly) | `pytest -m live` | Contrato con la API real de GitHub |

Detalle en [docs/testing.md](docs/testing.md). Antes de abrir un PR ejecuta `make check` (lint + tipos + tests con cobertura, lo mismo que el CI). Es recomendable instalar también los hooks: `pre-commit install`.

## CI/CD y producción

| Workflow | Qué hace |
|----------|----------|
| `ci.yml` | ruff, hadolint, actionlint, mypy, tests unitarios con cobertura (+ diff-cover ≥ 90 % en PRs), integración, e2e, build de imagen con Trivy, gitleaks y pip-audit (los avisos sin parche publicado se documentan en `.pip-audit-ignore.toml`) |
| `codeql.yml` | Análisis estático de seguridad (solo se ejecuta si el repositorio es público: code scanning no existe en privados de cuentas personales) |
| `release.yml` | Imagen en GHCR (`sha-*`, `main`, semver) con SBOM y provenance, release-please y el PDF de release notes generado por el propio RepoPulse (*dogfooding*) |
| `deploy.yml` | Despliegue por SSH a `staging` (automático) y `production` (con aprobación): migraciones, `--wait`, health check y rollback automático |
| `nightly.yml` | Tests live contra GitHub, pip-audit (mismo gate que el CI) y Trivy de la imagen publicada |

Producción: VPS Ubuntu 24.04 con Docker Compose y Caddy (TLS automático). Todo está en [deploy/](deploy/) y se explica en [docs/deploy.md](docs/deploy.md). La operación diaria está en [docs/runbook.md](docs/runbook.md).

## Estructura

```text
app/
  main.py            # create_app(): REST + /mcp + panel + legacy
  api/               # routers v1, health, legacy (deprecated), dependencias y errores
  web/               # panel HTMX (templates, static)
  mcp_servers/       # github, document, reports y servidor compuesto (HTTP/stdio)
  services/          # casos de uso: informes, repos, programaciones, entregas, usuarios
  reports/           # dominio puro: modelos, Conventional Commits, métricas, builders, resumen
  github/            # cliente async (ETag, reintentos, paginación segura) y validación
  rendering/         # plantillas Jinja y render MD/HTML/PDF/DOCX
  llm/               # proveedores, guardrails, presupuesto de tokens
  storage/ delivery/ jobs/ db/ auth/
  common/            # compatibilidad con la demo original
migrations/          # Alembic
tests/{unit,integration,e2e}/
deploy/              # compose.prod.yaml, Caddyfile, cloud-init, scripts, backups
docs/                # arquitectura, entorno local, MCP, tests, despliegue, runbook, ADRs
```

## Compatibilidad con la demo original

Se mantienen `/github/repo-summary`, `/github/search`, `/documents/convert` y `/download/{filename}`:

- Ahora usan el cliente MCP **en memoria**; ya no arrancan un subproceso por petición.
- Devuelven errores HTTP correctos en lugar de un 200 con error.
- La respuesta ya no expone rutas internas.
- En desarrollo son públicos (`LEGACY_PUBLIC=true`). En producción exigen API key.
- La conversión (también la de la tool `docs_convert_document_tool`) se hace en un proceso aparte con plazo
  (`CONVERT_TIMEOUT_SECONDS`, 60 s; 1 MB de Markdown a PDF tarda unos 23 s): python-markdown es cuadrático con
  algunas entradas y unos KB podían ocupar un hilo durante horas. Al agotarse responde `422`; si todas las
  conversiones simultáneas (una por CPU) siguen ocupadas durante ese plazo, `503`.

Los servidores MCP originales siguen pudiéndose lanzar por stdio (`python app/mcp_servers/github_server.py`), y `app/client/mcp_stdio_client.py` sigue siendo un cliente stdio de ejemplo.

## Licencia

[MIT](LICENSE).
