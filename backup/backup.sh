#!/bin/sh
# One database backup: dump -> check it's readable -> encrypt -> upload.
#
#   backup.sh scheduled   nightly run (from schedule.sh): daily/, plus weekly/
#                         on Sundays and monthly/ on the 1st
#   backup.sh manual      on demand, e.g. right before a deploy: manual/
#
# Old copies are deleted by the bucket's own lifecycle rules (per folder),
# never by this script. Success / failure is reported to HEALTHCHECK_URL when
# set, so a backup that silently stops working triggers an email.
set -eu

KIND="${1:-manual}"
DEST="${BACKUP_DEST:-r2:tetherle-backups}"
: "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE is not set}"
STAMP=$(date -u +%Y-%m-%dT%H%MZ)
NAME="tetherle-$STAMP.dump.gpg"
WORK=$(mktemp -d)

ping() {
    [ -n "${HEALTHCHECK_URL:-}" ] || return 0
    curl -fsS -m 10 --retry 3 -o /dev/null "$HEALTHCHECK_URL$1" || true
}

on_exit() {
    status=$?
    rm -rf "$WORK"
    if [ "$status" -ne 0 ]; then
        echo "backup: FAILED ($KIND, exit $status)" >&2
        # Only the nightly run feeds the "no backup in 24 h" check — a failed
        # manual run is visible right there in the terminal.
        [ "$KIND" = scheduled ] && ping /fail
    fi
}
trap on_exit EXIT

[ "$KIND" = scheduled ] && ping /start

echo "backup: dumping database ($KIND)"
pg_dump --format=custom --compress=9 --no-owner \
    -h "${PGHOST:-db}" -U "${PGUSER:-tetherle}" -d "${PGDATABASE:-tetherle_db}" \
    -f "$WORK/db.dump"

# A dump that can't be listed can't be restored — don't upload it.
pg_restore --list "$WORK/db.dump" > /dev/null

printf '%s' "$BACKUP_PASSPHRASE" | gpg --batch --yes --quiet \
    --pinentry-mode loopback --passphrase-fd 0 \
    --symmetric --cipher-algo AES256 \
    -o "$WORK/$NAME" "$WORK/db.dump"

upload() {
    rclone copyto "$WORK/$NAME" "$DEST/$1/$NAME"
    echo "backup: uploaded $1/$NAME"
}

if [ "$KIND" = scheduled ]; then
    upload daily
    [ "$(date -u +%u)" = 7 ] && upload weekly
    [ "$(date -u +%d)" = 01 ] && upload monthly
else
    upload manual
fi

SIZE=$(du -h "$WORK/$NAME" | cut -f1)
echo "backup: done ($SIZE)"
[ "$KIND" = scheduled ] && ping ""
exit 0
