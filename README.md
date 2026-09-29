# FastMCP Dual Server Demo

Proyecto demo MCP con dos servidores locales:

1. **GitHub MCP Server**: consulta la API pública de GitHub para obtener resumen de repositorios, últimos commits y búsqueda de repositorios.
2. **Document Converter MCP Server**: convierte contenido Markdown/HTML/texto a `markdown`, `html`, `docx` y `pdf`.
3. **FastAPI Gateway**: cliente HTTP de prueba que invoca los servidores MCP por transporte `stdio` usando `mcp.ClientSession`.

## Stack

- Python 3.12
- Docker Compose para WSL2 Ubuntu
- FastAPI + Uvicorn
- MCP por `stdio`
- GitHub REST API
- Conversión documental con `markdown`, `python-docx`, `reportlab`, `markdownify`, `pandoc` y LibreOffice disponibles en la imagen

## Estructura

```text
app/
  api.py                         # Gateway REST
  client/mcp_stdio_client.py      # Cliente MCP stdio
  common/github_api.py            # Cliente GitHub REST
  common/document_converter.py    # Conversor documental
  mcp_servers/github_server.py    # Servidor MCP GitHub
  mcp_servers/document_server.py  # Servidor MCP documentos
samples/example.md
docker-compose.yml
Dockerfile
Makefile
```

## Puesta en marcha en WSL2

```bash
cp .env.example .env
make build
make up
curl http://localhost:8080/health
```

Opcionalmente añade `GITHUB_TOKEN` en `.env` para mejorar límites de rate-limit de GitHub. Para repos públicos no es obligatorio.

## Pruebas REST

### Resumen de repositorio

```bash
curl -X POST http://localhost:8080/github/repo-summary \
  -H 'Content-Type: application/json' \
  -d '{"owner":"modelcontextprotocol","repo":"python-sdk"}'
```

### Buscar repositorios

```bash
curl -X POST http://localhost:8080/github/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"mcp python", "limit": 5}'
```

### Convertir documento a PDF

```bash
curl -X POST http://localhost:8080/documents/convert \
  -H 'Content-Type: application/json' \
  -d '{"text":"# Demo\n\nHola desde MCP", "source_format":"markdown", "output_format":"pdf"}'
```

La respuesta incluye `filename`, `path`, `bytes` y `mime`. Descarga el fichero:

```bash
# usa el valor de "filename" de la respuesta anterior
curl -L -o converted_document.pdf http://localhost:8080/download/converted_document_<uuid>.pdf
```

Formatos soportados en `output_format`: `markdown`, `html`, `docx`, `pdf`.

## Ejecutar servidores MCP manualmente

```bash
docker compose run --rm api python app/mcp_servers/github_server.py
docker compose run --rm api python app/mcp_servers/document_server.py
```

Estos procesos hablan JSON-RPC/MCP por stdin/stdout. No escribas logs en stdout dentro de servidores MCP; usa stderr/logging.

## Tests

```bash
make test
```

## Despliegue

### VPS barato con Docker

1. Instala Docker y Docker Compose plugin.
2. Copia el repo al servidor.
3. Crea `.env` con `GITHUB_TOKEN` opcional.
4. Ejecuta:

```bash
docker compose build
docker compose up -d
```

Para producción real, pon Nginx/Caddy delante con TLS y restringe `/download/*` según tu caso. El volumen `./data:/data` contiene los documentos generados.

### GitHub Actions sugerido

- Build de imagen Docker en cada push a `main`.
- Push a GHCR.
- Deploy por SSH al VPS ejecutando `docker compose pull && docker compose up -d`.

## Notas de diseño

- El gateway REST no implementa lógica de negocio: solo traduce HTTP a llamadas MCP.
- Los servidores MCP son independientes y se pueden conectar desde cualquier host compatible con MCP.
- El proyecto separa lógica reusable (`app/common`) de exposición MCP (`app/mcp_servers`).

## Referencias

- El SDK oficial de Python implementa servidores, clientes y transportes MCP como `stdio`, Streamable HTTP y SSE.
- FastMCP expone funciones Python como herramientas MCP mediante decoradores.
- La API REST de GitHub permite consultar repositorios públicos sin autenticación, aunque con límites más bajos.

### Archivos de conversiones independientes

Cada conversión genera un nombre `converted_document_<uuid>.<ext>`.
La API devuelve ese nombre en `filename`: úsalo en la ruta de descarga.
Las nuevas conversiones conservan los documentos generados anteriormente,
también cuando coinciden su formato o contenido.

Pruebas locales del conversor: `python -m pytest tests`.
