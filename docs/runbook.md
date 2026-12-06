# Runbook operativo de RepoPulse

Este runbook recoge las acciones habituales para operar RepoPulse en los VPS de `staging` y `production`.

## Acceso

```bash
ssh deploy@HOST
cd /opt/repopulse
./compose.sh ps
```

`./compose.sh` es `docker compose -f compose.prod.yaml` con la imagen desplegada: la lee en cada llamada de `.deployed_image`, donde la dejan `deploy.sh` y `rollback.sh`. No uses `docker compose` a secas: sin `IMAGE` se niega a actuar, y con un `IMAGE` exportado en la sesión un `up` cambiaría la aplicación a esa imagen sin avisar.

No edites secretos fuera de `/opt/repopulse/.env`; el fichero debe mantener permisos `600`. `.env` no define `IMAGE` (`deploy.sh` lo rechaza si lo hace).

## Hoja rápida de comandos

```bash
# Estado general
./compose.sh ps

# Logs
./compose.sh logs --tail=200 api
./compose.sh logs --tail=200 worker
./compose.sh logs --tail=200 scheduler

# Salud interna
./compose.sh exec -T api curl -fsS http://127.0.0.1:8080/ready

# Reiniciar servicios de aplicación
./compose.sh up -d --remove-orphans --wait api worker scheduler

# Escalar workers
./compose.sh up -d --scale worker=3

# Reintentar entregas
./compose.sh run --rm api python -m app.cli deliver <run_id>
```

## API caída

Síntomas:

- `https://DOMAIN/health` falla.
- `./compose.sh ps` muestra `api` unhealthy o reiniciando.

Diagnóstico:

```bash
./compose.sh ps
./compose.sh logs --tail=300 api
./compose.sh logs --tail=100 postgres redis
./compose.sh exec -T api curl -v http://127.0.0.1:8080/ready
```

Acciones:

1. Si `/ready` falla por DB o Redis, revisa esos servicios.
2. Si el fallo empezó tras un despliegue, ejecuta `./rollback.sh`.
3. Si falta configuración, corrige `.env`, valida permisos y recrea servicios:

   ```bash
   chmod 600 .env
   ./compose.sh up -d --remove-orphans --wait
   ```

## Worker atascado o cola acumulada

Diagnóstico:

```bash
./compose.sh logs --tail=300 worker
./compose.sh exec redis valkey-cli llen repopulse:reports
./compose.sh exec redis valkey-cli info memory
```

Acciones:

1. Escala temporalmente workers:

   ```bash
   ./compose.sh up -d --scale worker=3
   ```

2. Revisa errores de S3, GitHub o LLM en logs.
3. Si un run quedó inconsistente, reintenta entregas:

   ```bash
   ./compose.sh run --rm api python -m app.cli deliver <run_id>
   ```

## Programación sin próxima ejecución o canal de entrega inservible

- Una programación activa con `next_run_at` vacío tiene un cron o una zona horaria guardados que ya no se pueden planificar (p. ej. `0 0 31 2 *`, o una zona que tzdata retiró). El scheduler lanza la ejecución que tocaba, la deja sin próxima fecha y lo registra como `schedule_unschedulable` con el id, la expresión y la zona; el resto de programaciones sigue a su hora. Se arregla editando el cron o la zona (`PATCH /api/v1/schedules/{id}`), que vuelve a calcular la próxima ejecución.
- Una entrega `failed` con 0 intentos es un canal que no se pudo descifrar (cambió `FERNET_KEY`/`SECRET_KEY`) o que ya no pasa la validación (`delivery_channel_unusable` en el log del worker). Los demás canales de la programación se entregan igual. Vuelve a guardar los canales de la programación.

## Límite de GitHub API

Síntomas:

- Respuestas 403 con `rate limit`.
- Informes incompletos por falta de datos recientes.

Acciones:

1. Comprueba que `GITHUB_TOKEN` sea válido y tenga cuota suficiente.
2. Reduce frecuencia de schedules si el límite se agota a diario.
3. Rota token si está comprometido:

   ```bash
   nano .env
   chmod 600 .env
   ./compose.sh up -d --remove-orphans --wait
   ```

## Fallos de LLM

RepoPulse debe degradar a resumen determinista si `LLM_PROVIDER=none` o si el proveedor falla.

Diagnóstico:

```bash
./compose.sh logs --tail=300 worker | grep -i "llm\|openai\|anthropic\|azure"
```

Acciones:

1. Verifica claves y endpoint del proveedor.
2. Revisa `LLM_DAILY_TOKEN_BUDGET`.
3. Cambia temporalmente a `LLM_PROVIDER=none` para recuperar generación determinista.

## Errores S3

Síntomas:

- Informes generados pero sin artefactos descargables.
- Errores 403, 404 o timeout contra el endpoint S3.

Diagnóstico:

```bash
./compose.sh logs --tail=300 api worker | grep -i "s3\|storage"
./compose.sh run --rm api python - <<'PY'
from app.config import get_settings
s = get_settings()
print(s.s3_endpoint_url, s.s3_bucket, bool(s.s3_access_key_id), bool(s.s3_secret_access_key))
PY
```

Acciones:

1. Confirma bucket, región, endpoint y permisos.
2. Si el proveedor requiere endpoint público separado, revisa `S3_PUBLIC_ENDPOINT_URL`.
3. No actives `S3_CREATE_BUCKET=true` en producción salvo operación controlada.

## Disco lleno

Diagnóstico:

```bash
df -h
docker system df
./compose.sh logs --tail=50 postgres
```

Acciones:

```bash
docker image prune -f --filter "until=168h"
docker builder prune -f --filter "until=168h"
./compose.sh logs --tail=1 >/dev/null
```

Si el volumen de Postgres crece, aumenta disco o depura datos desde la aplicación; no borres ficheros dentro de `pgdata` manualmente.

## Problemas de certificados

Diagnóstico:

```bash
./compose.sh logs --tail=300 caddy
dig +short DOMAIN
curl -v https://DOMAIN/health
```

Acciones:

1. Verifica DNS `A`/`AAAA`.
2. Revisa que UFW permita `80/tcp`, `443/tcp` y `443/udp`.
3. Confirma `ACME_EMAIL` y `DOMAIN` en `.env`.
4. Reinicia Caddy:

   ```bash
   ./compose.sh up -d caddy
   ```

## Rotación de API keys

Crear una nueva:

```bash
./compose.sh run --rm api \
  python -m app.cli create-api-key --email usuario@example.com --name rotacion-YYYYMM --scopes read,write,mcp
```

Entrega la clave por un canal seguro y revoca la anterior desde la interfaz o procedimiento administrativo disponible.

## Backups y restauración

Listar backups:

```bash
./compose.sh run --rm backup sh -c '
  export AWS_ACCESS_KEY_ID="$BACKUP_S3_ACCESS_KEY_ID" AWS_SECRET_ACCESS_KEY="$BACKUP_S3_SECRET_ACCESS_KEY"
  export AWS_DEFAULT_REGION="${BACKUP_S3_REGION:-us-east-1}"
  aws s3 ls "s3://$BACKUP_S3_BUCKET/${BACKUP_PREFIX:-prod}/" --recursive --endpoint-url "$BACKUP_S3_ENDPOINT_URL"'
```

Las comillas simples importan: las variables `BACKUP_*` solo existen dentro del contenedor (vienen de `.env`).

Copia a demanda, sin esperar a la de las 03:15 UTC:

```bash
./compose.sh run --rm backup backup.sh
```

Restaurar en una ventana de mantenimiento:

```bash
./compose.sh stop api worker scheduler
./compose.sh run --rm \
  -e CONFIRM_RESTORE=yes \
  backup restore.sh prod/db-YYYYmmddTHHMMSSZ.dump
./compose.sh up -d --wait
```

## Postgres no arranca tras subir de versión

Síntoma: `postgres` se reinicia en bucle y su log dice `there appears to be PostgreSQL data in: /var/lib/postgresql/18/docker`. La imagen de una versión mayor (la 19) no abre el volumen creado con la anterior; los datos siguen intactos. El cambio se hace con volcado y restauración: [«Subir de versión mayor de Postgres»](deploy.md#subir-de-versión-mayor-de-postgres).

## Despliegue y rollback manual

```bash
# Desplegar una imagen exacta
./deploy.sh ghcr.io/jaisato/mcp_fastmcp_demo@sha256:...

# Volver a la imagen previa registrada
./rollback.sh

# Volver a una imagen concreta
./rollback.sh ghcr.io/jaisato/mcp_fastmcp_demo:sha-abcdef0
```

Recuerda: rollback no degrada la base de datos. Las migraciones deben ser backward compatible.
