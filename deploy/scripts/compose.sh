#!/usr/bin/env bash
set -Eeuo pipefail

# Compose de producción sobre la imagen desplegada: ./compose.sh ps, ./compose.sh up -d --wait…
#
# compose.prod.yaml pide IMAGE, y deploy.sh y rollback.sh apuntan en .deployed_image la que dejan en
# marcha. Aquí se lee en cada llamada: una orden manual no cambia la aplicación de imagen por un
# IMAGE que quedara en .env o en la sesión.

cd "$(dirname "$0")"

if [[ ! -s .deployed_image ]]; then
  echo "No hay .deployed_image: despliega primero con ./deploy.sh <imagen>" >&2
  exit 1
fi

IMAGE="$(<.deployed_image)" exec docker compose -f compose.prod.yaml "$@"
