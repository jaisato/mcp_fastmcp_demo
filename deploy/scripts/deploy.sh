#!/usr/bin/env bash
set -Eeuo pipefail

# Las migraciones deben ser compatibles hacia atrás (expand/contract): el rollback
# vuelve a una imagen anterior, pero no degrada la base de datos.

COMPOSE_FILE="compose.prod.yaml"
NEW_IMAGE="${1:?Uso: ./deploy.sh <imagen>}"
WORKDIR="/opt/repopulse"
HISTORY_FILE="deploy-history.log"
STATE_FILE=".deployed_image"

log() {
  printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

require_runtime_files() {
  if [[ "$(pwd)" != "$WORKDIR" ]]; then
    log "Este script debe ejecutarse desde $WORKDIR"
    return 1
  fi
  if [[ ! -f .env ]]; then
    log "Falta .env con los secretos del servidor"
    return 1
  fi
  local mode
  mode="$(stat -c '%a' .env)"
  if [[ "$mode" != "600" ]]; then
    log ".env debe tener permisos 600; permisos actuales: $mode"
    return 1
  fi
  # Con IMAGE en .env, un `docker compose` lanzado a mano cambiaría la aplicación a esa imagen sin avisar.
  if grep -q '^[[:space:]]*IMAGE=' .env; then
    log ".env no debe definir IMAGE: la imagen desplegada está en $STATE_FILE y la usa ./compose.sh"
    return 1
  fi
}

ready_check() {
  local attempt
  for attempt in $(seq 1 30); do
    if docker compose -f "$COMPOSE_FILE" exec -T api curl -fsS http://127.0.0.1:8080/ready >/dev/null; then
      log "API lista"
      return 0
    fi
    log "API aún no lista (${attempt}/30)"
    sleep 2
  done
  return 1
}

rollback_to_previous() {
  local previous="$1"
  if [[ -z "$previous" ]]; then
    log "No hay imagen anterior para rollback automático"
    return 1
  fi
  log "Rollback automático a $previous"
  IMAGE="$previous" docker compose -f "$COMPOSE_FILE" up -d --remove-orphans --wait --wait-timeout 180 || return
  IMAGE="$previous" ready_check
}

deploy_new_image() {
  export IMAGE="$NEW_IMAGE"
  docker compose -f "$COMPOSE_FILE" pull api worker scheduler migrate || return
  # La imagen de copias se construye aquí, a partir de ./backup: `up` reutiliza la que ya exista aunque
  # sus ficheros hayan cambiado. Si no han cambiado, la caché deja la misma imagen; sin la atestación
  # de procedencia, que le daría un identificador nuevo en cada despliegue.
  BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker compose -f "$COMPOSE_FILE" build backup || return
  docker compose -f "$COMPOSE_FILE" run --rm migrate || return
  docker compose -f "$COMPOSE_FILE" up -d --remove-orphans --wait --wait-timeout 180 || return
  ready_check
}

main() {
  require_runtime_files

  local previous=""
  if [[ -f "$STATE_FILE" ]]; then
    previous="$(<"$STATE_FILE")"
  fi

  log "Desplegando $NEW_IMAGE"
  if ! deploy_new_image; then
    log "El despliegue falló"
    if rollback_to_previous "$previous"; then
      log "Rollback completado"
    else
      log "Rollback no disponible o fallido"
    fi
    return 1
  fi

  printf '%s\n' "$NEW_IMAGE" > "$STATE_FILE"
  printf '%s image=%s previous=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$NEW_IMAGE" "${previous:-none}" >> "$HISTORY_FILE"
  docker image prune -f --filter "until=168h"
  log "Despliegue completado"
}

main "$@"
