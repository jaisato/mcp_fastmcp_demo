#!/usr/bin/env bash
set -Eeuo pipefail

log() {
  printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

require_env() {
  local name="$1"
  if [[ -z "${!name:-}" ]]; then
    log "Falta la variable $name"
    return 1
  fi
}

main() {
  local object_key="${1:?Uso: restore.sh <clave-s3-del-dump>}"
  if [[ "${CONFIRM_RESTORE:-}" != "yes" ]]; then
    log "Restauración bloqueada: exporta CONFIRM_RESTORE=yes"
    return 1
  fi

  require_env POSTGRES_USER
  require_env POSTGRES_PASSWORD
  require_env POSTGRES_DB
  require_env BACKUP_S3_ENDPOINT_URL
  require_env BACKUP_S3_BUCKET
  require_env BACKUP_S3_ACCESS_KEY_ID
  require_env BACKUP_S3_SECRET_ACCESS_KEY

  export PGHOST="${PGHOST:-postgres}"
  export PGUSER="$POSTGRES_USER"
  export PGPASSWORD="$POSTGRES_PASSWORD"
  export PGDATABASE="$POSTGRES_DB"
  export AWS_ACCESS_KEY_ID="$BACKUP_S3_ACCESS_KEY_ID"
  export AWS_SECRET_ACCESS_KEY="$BACKUP_S3_SECRET_ACCESS_KEY"
  export AWS_DEFAULT_REGION="${BACKUP_S3_REGION:-us-east-1}"

  # dump_file es global a propósito: el trap EXIT salta al terminar el script, ya fuera de main,
  # y con una variable local `set -u` lo abortaba (salida 1 tras una restauración correcta).
  local work_dir
  work_dir="${BACKUP_WORK_DIR:-/var/lib/postgresql}"
  dump_file="${work_dir}/restore.dump"
  trap 'rm -f "$dump_file"' EXIT

  log "Descargando s3://$BACKUP_S3_BUCKET/$object_key"
  aws s3 cp "s3://$BACKUP_S3_BUCKET/$object_key" "$dump_file" --endpoint-url "$BACKUP_S3_ENDPOINT_URL"

  log "Restaurando $PGDATABASE; detén api/worker/scheduler antes de usar este comando"
  pg_restore --clean --if-exists --no-owner -d "$PGDATABASE" "$dump_file"
  log "Restauración completada"
}

main "$@"
