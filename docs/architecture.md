# Arquitectura de RepoPulse

## Visión general

RepoPulse es un **monolito modular**: una sola imagen Docker que se ejecuta como tres procesos.

| Proceso | Comando | Responsabilidad |
|---------|---------|-----------------|
| `api` | `uvicorn app.main:create_app --factory` | REST `/api/v1`, MCP `/mcp`, panel web, endpoints legacy, `/health`, `/ready`, `/metrics` |
| `worker` | `taskiq worker app.jobs.broker:broker app.jobs.tasks` | Genera informes y hace las entregas |
| `scheduler` | `python -m app.jobs.scheduler` | Convierte las programaciones vencidas en ejecuciones encoladas (un único líder) |

```mermaid
flowchart TB
  subgraph Adaptadores
    REST[api/v1.py]
    MCP[mcp_servers/*]
    WEB[web/routes.py]
    CLI[cli.py]
    TASK[jobs/tasks.py]
  end
  subgraph Servicios
    RS[services/reports.py]
    SS[services/schedules.py]
    DS[services/deliveries.py]
    US[services/users.py]
    RP[services/repositories.py]
  end
  subgraph Dominio_puro[Dominio puro]
    B[reports/builders.py]
    M[reports/metrics.py]
    C[reports/conventional.py]
    S[reports/summary.py]
  end
  subgraph Infraestructura
    GH[github/client.py]
    R[rendering/render.py]
    ST[storage/base.py]
    L[llm/*]
    D[delivery/senders.py]
    DB[db/models.py]
  end
  REST & MCP & WEB & CLI & TASK --> RS & SS & DS & US & RP
  RS --> B & S & R & ST & DB
  B --> GH
  B --> M & C
  S --> L
  DS --> D & ST
```

- **Adaptadores finos**: REST, MCP, panel, CLI y tareas solo traducen el protocolo a llamadas a servicios.
- **Dominio puro** (`app/reports`): funciones sin IO. Datos crudos de GitHub entran y un modelo pydantic sale. Se testea con fixtures al ~100 %.
- **`AppContext`** (`app/context.py`): contenedor de dependencias por proceso (engine, sessionmaker, Redis, GitHubClient, storage, LLM, rate limiter, SecretBox). Los tests lo construyen con SQLite, almacenamiento local, LLM `fake` y GitHub simulado.

## Flujo de un informe

```mermaid
sequenceDiagram
  participant C as Cliente (REST/MCP/panel)
  participant A as api
  participant Q as Valkey (cola)
  participant W as worker
  participant G as GitHub
  participant L as LLM
  participant S as S3
  C->>A: POST /api/v1/reports/... (Idempotency-Key)
  A->>A: valida params, crea report_run (queued)
  A->>Q: encola generate_report(run_id)
  A-->>C: 202 {id} (o 200 si ?wait= y terminó)
  Q->>W: tarea
  W->>G: datos (ETag en Valkey: las 304 no gastan cuota)
  W->>W: métricas + builder puro
  W->>L: resumen (datos delimitados, sin tools)
  L-->>W: texto -> saneado (o fallback determinista)
  W->>W: render MD -> HTML (nh3) -> PDF / DOCX
  W->>S: artefactos (reports/aaaa/mm/run_id/...)
  W->>W: report_run = succeeded (+ report_data JSON)
  opt ejecución programada
    W->>W: entregas (webhook HMAC, Slack, email, GitHub) con reintentos
  end
  C->>A: GET /reports/{id}/artifacts/pdf
  A-->>C: 302 a URL firmada (TTL)
```

- **Idempotencia**:
  - `Idempotency-Key` por identidad durante 24 h.
  - El scheduler usa `schedule:<id>:<fecha>`.
  - `execute_run` no repite una ejecución que ya terminó con éxito.
- **Reintentos**:
  - Errores transitorios (GitHub 5xx, rate limit secundario, S3): hasta 3 intentos con backoff.
  - Errores permanentes (repo inexistente, parámetros, render): fallo inmediato con mensaje claro.
- **Rate limit de GitHub**: caché ETag, backoff ante `Retry-After` y fallo claro si la cuota se agota (`reset_at`).

## MCP

- `mcp_servers/composed.py` monta tres servidores FastMCP con namespaces: `github_*`, `docs_*` y `reports_*`. El recurso `repopulse://reports/{run_id}` se registra en el servidor raíz.
- HTTP: `http_app(path="/mcp", stateless_http=True)` montado en FastAPI (`app.mount("/", mcp_app)` al final). Al ser stateless, no hace falta sticky session.
- Auth: `ApiKeyTokenVerifier` (un `TokenVerifier` de FastMCP) valida el Bearer contra `api_keys`. El scope `mcp` es obligatorio (403 si falta). Las tools de escritura exigen además `write`.
- stdio: `python -m app.mcp_servers.composed`. Crea su propio `AppContext` y actúa con identidad de sistema (uso local).
- Los endpoints legacy usan `fastmcp.Client(server)` **en memoria**, sin subproceso.

## Modelo de datos

| Tabla | Propósito |
|-------|-----------|
| `users` | Email, hash argon2, rol (`admin`/`editor`/`viewer`) |
| `api_keys` | Prefijo, hash SHA-256, scopes, caducidad, revocación, último uso |
| `repositories` | Repos registrados y `llm_allowed` (política de privacidad) |
| `schedules` | Cron + zona horaria, parámetros, formatos, canales (secretos cifrados con Fernet), `next_run_at` |
| `report_runs` | Estado, parámetros, resumen, uso del LLM, `report_data` (JSON del informe), errores, tiempos |
| `report_artifacts` | Formato, clave S3, tamaño, MIME, sha256 |
| `deliveries` | Canal, destino (sin secretos), estado, intentos, último error |
| `audit_log` | Quién hizo qué (altas, bajas, revocaciones…) |

Las migraciones (Alembic) deben ser **expand/contract**: el rollback de despliegue no degrada la base de datos.

## Seguridad (resumen)

Ver la sección *Seguridad* del [README](../README.md). Estos son los puntos de control del código:

| Riesgo | Control | Código |
|--------|---------|--------|
| Path injection con el token de GitHub | Validación de owner/repo/ref | `github/validation.py` |
| Fuga del token por paginación | Solo se siguen enlaces del mismo host | `GitHubClient._check_same_host` |
| XSS / inyección en informes | `md_escape` + nh3 | `rendering/render.py` |
| SSRF desde PDF/DOCX | `URLFetcher(allowed_protocols={"data"})` en WeasyPrint y AST sin imágenes en pandoc | `rendering/render.py` |
| Prompt injection | Delimitación, sin tools, saneado de la salida y fallback | `llm/guardrails.py` |
| SSRF en webhooks | Resolución DNS + bloqueo de IPs no globales, sin redirecciones | `delivery/senders.py` |
| Secretos de canales | Fernet (`FERNET_KEY` o derivada de `SECRET_KEY`) | `auth/security.py` |
| CSRF en el panel | Token por sesión; la cookie solo autoriza lecturas en la API | `web/routes.py`, `api/deps.py` |

## Limitaciones conocidas y evolución

- Single-tenant (una organización por despliegue). Multi-tenant, login con GitHub OAuth y GitHub App (más cuota) quedan para la F8 del plan.
- GraphQL reduciría llamadas en informes de muchos repos.
- La imagen pesa ~1 GB (pandoc ~190 MB, venv con bytecode ~350 MB). Se puede adelgazar si hiciera falta.
- Los tags/releases creados por release-please con `GITHUB_TOKEN` no disparan otros workflows. Hay que definir `RELEASE_PLEASE_TOKEN`.
