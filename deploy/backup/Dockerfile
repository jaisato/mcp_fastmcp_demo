FROM postgres:19-alpine

# Sin fijar versiones (como DL3008 en .hadolint.yaml): Alpine retira del repositorio las anteriores.
# hadolint ignore=DL3018
RUN apk add --no-cache aws-cli curl

COPY backup.sh restore.sh /usr/local/bin/

RUN chmod +x /usr/local/bin/backup.sh /usr/local/bin/restore.sh \
    && printf '15 3 * * * /usr/local/bin/backup.sh >> /proc/1/fd/1 2>> /proc/1/fd/2\n' > /etc/crontabs/root

# CMD y no ENTRYPOINT: `docker compose run --rm backup restore.sh <clave>` debe ejecutar el script;
# como ENTRYPOINT, crond recibía la orden como argumentos y se quedaba en primer plano sin hacer nada.
ENTRYPOINT []
CMD ["crond", "-f", "-l", "8"]
