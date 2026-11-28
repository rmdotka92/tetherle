# Nightly database backup helper — see backup/backup.sh and docs/backup-restore.md.
# Same Postgres major version as the db service, so pg_dump always matches it.
FROM postgres:16-alpine

RUN apk add --no-cache rclone gnupg curl

COPY backup.sh schedule.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/backup.sh /usr/local/bin/schedule.sh

ENTRYPOINT ["/usr/local/bin/schedule.sh"]
