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
  # y con una variable local `set -u` lo abortaba (salida 1 tras un backup correcto, dump sin borrar).
  local timestamp prefix work_dir object_key retention_days cutoff_epoch
  timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
  prefix="${BACKUP_PREFIX:-prod}"
  prefix="${prefix#/}"
  prefix="${prefix%/}"
  work_dir="${BACKUP_WORK_DIR:-/var/lib/postgresql}"
  dump_file="${work_dir}/db-${timestamp}.dump"
  object_key="${prefix}/db-${timestamp}.dump"
  retention_days="${BACKUP_RETENTION_DAYS:-14}"
  # Aritmética y no `date -d "N days ago"`: el date de BusyBox (Alpine) no entiende fechas relativas.
  cutoff_epoch="$(( $(date -u +%s) - retention_days * 86400 ))"

  trap 'rm -f "$dump_file"' EXIT

  log "Creando backup lógico de $PGDATABASE"
  pg_dump -Fc -f "$dump_file"

  log "Subiendo backup a s3://$BACKUP_S3_BUCKET/$object_key"
  aws s3 cp "$dump_file" "s3://$BACKUP_S3_BUCKET/$object_key" --endpoint-url "$BACKUP_S3_ENDPOINT_URL"

  log "Eliminando backups anteriores a $retention_days días"
  while read -r object_date object_time _ object_path; do
    if [[ -z "${object_path:-}" ]]; then
      continue
    fi
    local object_epoch
    object_epoch="$(date -u -d "${object_date} ${object_time}" +%s)"
    if (( object_epoch < cutoff_epoch )); then
      aws s3 rm "s3://$BACKUP_S3_BUCKET/$object_path" --endpoint-url "$BACKUP_S3_ENDPOINT_URL"
    fi
  done < <(aws s3 ls "s3://$BACKUP_S3_BUCKET/$prefix/" --recursive --endpoint-url "$BACKUP_S3_ENDPOINT_URL" || true)

  if [[ -n "${BACKUP_HEARTBEAT_URL:-}" ]]; then
    curl -fsS --retry 3 "$BACKUP_HEARTBEAT_URL" >/dev/null
  fi

  log "Backup completado"
}

main "$@"
