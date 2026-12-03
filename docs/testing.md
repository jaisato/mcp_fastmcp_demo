# Estrategia de tests

## Pirámide

| Nivel | Ubicación | Dependencias | Cuándo corre |
|-------|-----------|--------------|--------------|
| Unit / componente | `tests/unit/` | Ninguna: SQLite (aiosqlite), almacenamiento local, broker en memoria, LLM `fake`, GitHub simulado con respx, S3 con moto, SMTP con aiosmtpd | `make test` y en cada PR (job `unit`) |
| Integración | `tests/integration/` (`-m integration`) | Postgres 19, Valkey y RustFS reales | `make test-integration` y en cada PR (job `integration`) |
| E2E | `tests/e2e/` (`-m e2e`) | Stack completo + `github-stub` + Mailpit | `make test-e2e` y en cada PR (job `e2e`) |
| Live | `tests/live/` (`-m live`) | API real de GitHub | Nightly (`nightly.yml`) o `RUN_LIVE_TESTS=1` |

## Qué se prueba en unit

| Área | Ficheros | Técnicas |
|------|----------|----------|
| Validación de identificadores GitHub | `test_validation.py`, `test_github_ref_validation.py` | Parametrización + **hypothesis** (ninguna ref aceptada puede reescribir la URL) |
| Conventional Commits | `test_conventional.py` | Casos y property test (nunca lanza excepciones) |
| Métricas y score de salud | `test_metrics.py`, `test_builders.py` | Funciones puras con fixtures de GitHub (`tests/support.py`) |
| Cliente GitHub | `test_github_client.py` | respx: ETag/304, paginación, enlaces a otro host, rate limit, reintentos 5xx/red, mapeo de errores |
| Resumen LLM | `test_summary_llm.py` | Guardrails, saneado, caché, presupuesto, fallback y proveedores reales con `httpx2.MockTransport` (sin red) |
| Render | `test_rendering.py` | **Snapshots** (syrupy) del Markdown; HTML sin XSS; PDF con pypdf; DOCX con python-docx; eliminación de imágenes y contenido raw |
| Almacenamiento | `test_storage.py` | Local + S3 con **moto** (URL firmada con el endpoint público) |
| Seguridad | `test_security.py`, `test_users_stdio.py` | API keys, argon2, scopes, Fernet, configuración de producción insegura, keys caducadas o revocadas |
| Entregas | `test_delivery.py`, `test_services.py` | Validación y cifrado de canales, anti-SSRF, firma HMAC, SMTP real (aiosmtpd), GitHub simulado, reintentos |
| API REST | `test_api.py` | httpx + ASGITransport: auth, scopes, rate limit, idempotencia, flujo completo, CRUDs |
| MCP | `test_mcp.py` | `fastmcp.Client` en memoria (**snapshot del contrato de tools**), recurso, prompts y `/mcp` con Bearer (401/403/200) |
| Panel | `test_web.py` | Login, CSRF, límite de intentos, roles, HTMX (`HX-Redirect`, `HX-Refresh`) y flujos completos |
| Legacy y CLI | `test_legacy.py`, `test_cli.py` | Compatibilidad del contrato original, path traversal y comandos typer |

## Umbrales

- Cobertura line + branch **≥ 85 %** global (`[tool.coverage.report] fail_under`). Hoy está en torno al 93 %.
- **diff-cover ≥ 90 %** sobre las líneas nuevas de cada PR (job `unit`).
- mypy en modo estricto para `app.reports`, `app.github`, `app.services` y `app.llm`.

## Convenciones

- Los tests unitarios **no tocan la red**: `fake_github` registra respx con `assert_all_mocked=True`. Cualquier petición HTTP no prevista falla.
- `tests/_env.py` captura el entorno real antes de que `conftest.py` lo sobrescriba. Los tests de integración, e2e y live lo usan para llegar a los servicios reales.
- Snapshots: tras un cambio intencionado de plantillas o del contrato MCP, regenera con `pytest --snapshot-update` y revisa el diff.
- El lifespan de la app se ejecuta en una tarea propia (`run_lifespan`), porque los task groups de anyio lo exigen.
