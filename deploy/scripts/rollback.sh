#!/usr/bin/env bash
set -Eeuo pipefail

COMPOSE_FILE="compose.prod.yaml"
WORKDIR="/opt/repopulse"
HISTORY_FILE="deploy-history.log"
STATE_FILE=".deployed_image"

log() {
  printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

resolve_image() {
  if [[ $# -gt 0 && -n "${1:-}" ]]; then
    printf '%s\n' "$1"
    return 0
  fi
  if [[ ! -f "$HISTORY_FILE" ]]; then
    log "No existe $HISTORY_FILE y no se indicó imagen"
    return 1
  fi
  awk '
    END {
      for (i = 1; i <= NF; i++) {
        if ($i ~ /^previous=/) {
          sub(/^previous=/, "", $i)
          if ($i != "" && $i != "none") {
            print $i
            exit 0
          }
        }
      }
      exit 1
    }
  ' "$HISTORY_FILE"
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

main() {
  if [[ "$(pwd)" != "$WORKDIR" ]]; then
    log "Este script debe ejecutarse desde $WORKDIR"
    return 1
  fi
  if [[ ! -f .env ]]; then
    log "Falta .env"
    return 1
  fi

  local image
  image="$(resolve_image "${1:-}")"
  log "Redesplegando $image sin degradar migraciones"
  export IMAGE="$image"
  docker compose -f "$COMPOSE_FILE" pull api worker scheduler
  docker compose -f "$COMPOSE_FILE" up -d --remove-orphans --wait --wait-timeout 180
  ready_check
  printf '%s\n' "$image" > "$STATE_FILE"
  printf '%s image=%s rollback=true\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$image" >> "$HISTORY_FILE"
  log "Rollback completado"
}

main "$@"
