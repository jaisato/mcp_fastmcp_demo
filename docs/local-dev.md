# Desarrollo local con Docker en WSL2 (Ubuntu)

## 1. Preparar WSL2

1. **Docker**, una de dos:
   - Docker Desktop con *Settings → Resources → WSL integration* activado para tu distro Ubuntu.
   - Docker Engine nativo dentro de Ubuntu, con `systemd=true` en `/etc/wsl.conf` y tu usuario en el grupo `docker`.
2. **Memoria**: el stack (Postgres, Valkey, RustFS, WeasyPrint) va cómodo con 6-8 GB. En `C:\Users\<tú>\.wslconfig`:
   ```ini
   [wsl2]
   memory=8GB
   processors=4
   ```
   Después ejecuta `wsl --shutdown` para aplicarlo.
3. **Git desde Ubuntu**, no desde Windows:
   ```bash
   git config --global core.autocrlf input
   git config --global core.eol lf
   ```
4. Herramientas: `sudo apt install make`. Opcionalmente, [uv](https://docs.astral.sh/uv/) (para ejecutar tests fuera de Docker) y Node (para MCP Inspector).

> ⚠️ **Clona dentro del sistema de ficheros de Linux** (`~/projects/...`), nunca en `/mnt/c/...`. Así evitas CRLF (que rompe `make` y los scripts), permisos raros y la lentitud de la recarga en caliente. Si ya clonaste con Git for Windows, ejecuta `make lf` o vuelve a clonar desde Ubuntu. El repo incluye `.gitattributes` con `eol=lf`.

## 2. Arrancar

```bash
make bootstrap   # primera vez: build, infraestructura, migraciones, admin + API key
make up          # todo el stack
make logs        # logs de api, worker y scheduler
```

`make bootstrap` crea un `.env` vacío para tus secretos. Los valores por defecto de desarrollo están en `.env.example`, que compose carga siempre. Tu `.env` sobrescribe esos valores.

| Variable | Para qué |
|----------|----------|
| `GITHUB_TOKEN` | Token fine-grained de solo lectura: sube el límite de 60 a 5000 peticiones/h |
| `LLM_PROVIDER` + `LLM_MODEL` + clave | Resúmenes reales (`openai`, `azure_openai`, `anthropic`). Por defecto, `fake` |

## 3. Servicios y puertos

Todos los puertos se publican solo en `127.0.0.1` del host: `localhost:<puerto>` funciona desde Ubuntu y desde el navegador de Windows, pero nada queda accesible desde la red. El stack usa credenciales de desarrollo (Postgres `repopulse`/`repopulse`, RustFS `repopulse`/`repopulse-dev-secret`, Valkey sin contraseña, Mailpit sin login) y Docker publica los puertos saltándose las reglas de `ufw`, así que en `0.0.0.0` quedarían abiertos a toda la red.

Si necesitas llegar desde otro equipo, lo más seguro es un túnel SSH (`ssh -L 8080:127.0.0.1:8080 <host>`). Como alternativa, `BIND_ADDRESS=0.0.0.0` en `.env` (o exportada en el shell; Compose la lee al interpolar `compose.yaml`, no desde `.env.example`) publica **todos** los puertos en todas las interfaces: solo en una red de confianza, y ajusta `PUBLIC_BASE_URL` y `S3_PUBLIC_ENDPOINT_URL` a la IP del host para que los enlaces y las URLs firmadas funcionen desde fuera.

| Servicio | Puerto (en `127.0.0.1`) | Notas |
|----------|-------------------------|-------|
| api | 8080 | Recarga en caliente (`--reload`) con el código montado en `/workspace` |
| worker / scheduler | — | Tras cambiar código de informes, reinícialos con `make restart` |
| postgres | 5432 | `repopulse` / `repopulse`; datos en el volumen `pgdata`. Postgres 19 no arranca sobre un volumen creado con la 18: `make clean` (borra los datos locales) y `make bootstrap` |
| redis (Valkey) | 6379 | Cola de Taskiq, caché ETag de GitHub, rate limit y presupuesto del LLM |
| s3 (RustFS) | 9000 (API) · 9001 (consola) | El bucket se crea solo (`S3_CREATE_BUCKET=true`) |
| mailpit | 8025 (UI) · 1025 (SMTP) | Captura todos los emails |
| github-stub | 8081 | Solo con `--profile e2e` |

Las URLs firmadas usan `S3_PUBLIC_ENDPOINT_URL=http://localhost:9000`, así que funcionan desde el navegador de Windows.

## 4. Tareas habituales

```bash
make test               # tests unitarios dentro del contenedor (sin servicios externos)
make cov                # con cobertura (falla por debajo del 85 %)
make lint / make fmt    # ruff
make typecheck          # mypy
make check              # lint + typecheck + cov (lo mismo que el CI)
make test-integration   # contra Postgres/Valkey/RustFS del compose (usa una BD *_it y Redis db 1)
make test-e2e           # stack completo con GitHub simulado; después, `make up` para volver a GitHub real
make makemigration m="añade columna x"   # autogenera una migración Alembic (revísala)
make migrate
make shell              # bash en el contenedor
make down / make clean  # parar / parar y BORRAR volúmenes
```

Fuera de Docker también puedes usar `uv`: `uv sync && uv run pytest -m "not integration and not e2e and not live"`. En ese caso necesitas `pandoc` y las librerías de Pango en el host (`sudo apt install pandoc libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`).

## 5. MCP en local

- **HTTP**: `http://localhost:8080/mcp` con `Authorization: Bearer <API key con scope mcp>`. Ver [mcp-clients.md](mcp-clients.md).
- **MCP Inspector**: `make mcp-inspector`, luego *Transport: Streamable HTTP*, URL `http://localhost:8080/mcp` y la cabecera `Authorization`.
- **stdio**: `make mcp-stdio` (útil para configurar un host MCP que lance procesos).

## 6. Dev Container (opcional)

`.devcontainer/devcontainer.json` reutiliza `compose.yaml`. Desde VS Code conectado a WSL, usa *Dev Containers: Reopen in Container* para trabajar dentro del servicio `api` con el intérprete `/opt/venv/bin/python`.

## 7. Problemas frecuentes

| Síntoma | Solución |
|---------|----------|
| `make: *** missing separator` o `$'\r': command not found` | Finales CRLF: `make lf` o vuelve a clonar desde Ubuntu |
| Ficheros de `data/` propiedad de root | La imagen dev usa tu UID/GID (`LOCAL_UID`/`LOCAL_GID` los pasa el Makefile); reconstruye con `make build` |
| `403 rate limit` de GitHub | Añade `GITHUB_TOKEN` a `.env` y ejecuta `make restart` |
| El worker no refleja cambios | `make restart` (solo la API tiene recarga en caliente) |
| `postgres` se reinicia en bucle y el log dice `there appears to be PostgreSQL data in: /var/lib/postgresql/18/docker` | El volumen `pgdata` se creó con Postgres 18 y la imagen ya es la 19, que no lo convierte sola. Recréalo: `make clean` (borra los datos locales) y `make bootstrap`. Para un servidor con datos, ver [deploy.md](deploy.md#subir-de-versión-mayor-de-postgres) |
| Puerto ocupado (5432, 6379…) | Para el servicio local o cambia el mapeo de puertos en `compose.yaml` |
| No llego al stack desde otro equipo | Los puertos solo se publican en `127.0.0.1`: túnel SSH o `BIND_ADDRESS=0.0.0.0` (ver §3) |
