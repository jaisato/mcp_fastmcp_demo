FROM postgres:18-alpine

RUN apk add --no-cache aws-cli curl

COPY backup.sh restore.sh /usr/local/bin/

RUN chmod +x /usr/local/bin/backup.sh /usr/local/bin/restore.sh \
    && printf '15 3 * * * /usr/local/bin/backup.sh >> /proc/1/fd/1 2>> /proc/1/fd/2\n' > /etc/crontabs/root

ENTRYPOINT ["crond", "-f", "-l", "8"]
