# Despliegue de RepoPulse

Esta guía describe el despliegue elegido para RepoPulse: un VPS Ubuntu 24.04 por entorno, Docker Compose, Caddy con TLS automático y objetos en S3 compatible gestionado.

## Arquitectura

```mermaid
flowchart LR
  U[Usuarios / GitHub] -->|HTTPS| C[Caddy]
  C -->|red web| A[API RepoPulse]
  A -->|red internal| P[(Postgres)]
  A -->|red internal| R[(Valkey)]
  A -->|S3 API| S[(S3 gestionado)]
  W[Worker taskiq] --> P
  W --> R
  W --> S
  Sch[Scheduler] --> P
  Sch --> R
  B[Backup diario] -->|pg_dump| P
  B -->|dump cifrado por proveedor| SB[(Bucket backups)]
```

- Solo `caddy` publica puertos (`80`, `443/tcp`, `443/udp`).
- `api`, `worker`, `scheduler`, `migrate`, `postgres`, `redis` y `backup` viven en la red interna.
- `/metrics` no se expone públicamente; debe consultarse desde la red interna usando `METRICS_TOKEN`.
- Los secretos de aplicación viven únicamente en `/opt/repopulse/.env` con permisos `600`.

## Prerrequisitos

1. VPS Ubuntu 24.04 para `staging` y otro para `production`.
2. Registros DNS `A`/`AAAA` apuntando cada dominio al VPS correspondiente.
3. Bucket S3 compatible gestionado para artefactos y otro prefijo o bucket para backups.
4. Repositorio GitHub `jaisato/mcp_fastmcp_demo` con GitHub Environments:
   - `staging`: despliegue automático tras publicar imagen desde `main`.
   - `production`: protegido con revisores obligatorios antes de ejecutar el despliegue.
5. Secretos por Environment:
   - `SSH_HOST`
   - `SSH_USER`
   - `SSH_PRIVATE_KEY`
   - `SSH_KNOWN_HOSTS`
6. Variable por Environment:
   - `DOMAIN`

## Provisioning inicial

1. Crea el VPS con `deploy/cloud-init.yaml`.
2. Sustituye `ssh-ed25519 AAAA_REEMPLAZAR_CLAVE_PUBLICA` por la clave pública de despliegue.
3. Espera a que `cloud-init` termine:

   ```bash
   cloud-init status --wait
   ```

4. Copia los ficheros de despliegue a `/opt/repopulse` si todavía no se ha ejecutado el workflow:

   ```bash
   scp deploy/compose.prod.yaml deploy/Caddyfile deploy/.env.prod.example deploy@HOST:/opt/repopulse/
   scp -r deploy/backup deploy@HOST:/opt/repopulse/
   scp deploy/scripts/deploy.sh deploy/scripts/rollback.sh deploy@HOST:/opt/repopulse/
   ```

5. En el servidor, crea `.env` a partir del ejemplo:

   ```bash
   cd /opt/repopulse
   cp .env.prod.example .env
   chmod 600 .env
   nano .env
   ```

6. Genera secretos:

   ```bash
   openssl rand -base64 48
   python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
   ```

7. Ejecuta el primer despliegue desde `Actions > Deploy > workflow_dispatch`.
   - `environment`: `staging` o `production`.
   - `image`: `ghcr.io/jaisato/mcp_fastmcp_demo:main` o una referencia con digest.

8. Crea el primer administrador:

   ```bash
   cd /opt/repopulse
   docker compose -f compose.prod.yaml run --rm api python -m app.cli create-admin --email admin@example.com
   ```

## Cómo funcionan los despliegues

- `release.yml` construye y publica la imagen runtime en GHCR.
- `deploy.yml` despliega automáticamente a `staging` cuando el workflow `Release` termina correctamente en `main`.
- `production` se despliega manualmente con `workflow_dispatch` y debe estar protegido por revisores en GitHub Environments.
- `deploy.sh`:
  1. verifica que `/opt/repopulse/.env` exista y tenga modo `600`;
  2. guarda la imagen anterior desde `.deployed_image`;
  3. ejecuta `docker compose pull`;
  4. corre `alembic upgrade head` con el servicio `migrate`;
  5. levanta los servicios con `--wait`;
  6. comprueba `/ready` dentro del contenedor `api`;
  7. escribe `.deployed_image` y `deploy-history.log`.

## Rollbacks

Rollback automático:

- Si el despliegue falla después de tener una imagen anterior, `deploy.sh` intenta volver a esa imagen.
- No se ejecutan downgrades de base de datos.

Rollback manual:

```bash
cd /opt/repopulse
./rollback.sh
# o una imagen concreta
./rollback.sh ghcr.io/jaisato/mcp_fastmcp_demo@sha256:...
```

Las migraciones deben seguir la estrategia expand/contract: primero añadir estructuras compatibles, después desplegar código que las use y finalmente retirar lo antiguo en otra release.

## Zero-downtime: notas y límites

- Compose recrea contenedores; puede haber conexiones cortadas durante unos segundos.
- Caddy reintenta contra `api` y usa `/health`, pero no hay balanceo multi-host.
- Las migraciones largas pueden ampliar la ventana de riesgo.
- Para cambios incompatibles, usa `staging` y migraciones expand/contract antes de producción.

## Staging

`staging` debe usar un VPS, dominio, bucket S3 y `.env` independientes. El workflow automático despliega la etiqueta `sha-<short>` generada desde `main`.

## Rotación de secretos

- `SECRET_KEY`: invalida sesiones firmadas; programa una ventana de mantenimiento si afecta a usuarios activos.
- `FERNET_KEY` o `SECRET_KEY`: si cambia la clave efectiva de Fernet, se rompen secretos cifrados de canales; vuelve a introducirlos.
- `GITHUB_TOKEN`, S3, SMTP y LLM: rota primero en el proveedor, actualiza `/opt/repopulse/.env`, luego despliega o reinicia:

  ```bash
  docker compose -f compose.prod.yaml up -d --remove-orphans --wait
  ```

## Backups y restore drill

- Objetivo RPO: 24 horas.
- Objetivo RTO: 1 hora.
- El servicio `backup` ejecuta `pg_dump -Fc` a las 03:15 UTC del contenedor y sube el dump al bucket configurado.
- Retención por defecto: 14 días.

Drill de restauración recomendado en `staging`:

```bash
cd /opt/repopulse
docker compose -f compose.prod.yaml stop api worker scheduler
docker compose -f compose.prod.yaml run --rm \
  -e CONFIRM_RESTORE=yes \
  backup restore.sh prod/db-YYYYmmddTHHMMSSZ.dump
docker compose -f compose.prod.yaml up -d --wait
```

## Observabilidad

- Logs JSON por `json-file` con rotación de 10 MB y 5 ficheros.
- Salud pública: `GET /health`.
- Preparación interna: `GET /ready`.
- Métricas: `/metrics` bloqueado por Caddy; consúmelo desde red interna con `METRICS_TOKEN`.
- Sentry: configura `SENTRY_DSN`.
- Scheduler: configura `SCHEDULER_HEARTBEAT_URL` con Healthchecks.io o equivalente.
- Uptime externo: monitoriza `https://DOMAIN/health`.
