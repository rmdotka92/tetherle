#!/bin/sh
# Runs backup.sh once a day at BACKUP_HOUR_UTC (default 3 = 03:00 UTC, five
# hours after the 22:00 UTC puzzle reset). A plain sleep loop instead of cron:
# cron jobs don't see the container's environment variables, which hold every
# setting backup.sh needs.
set -u

HOUR="${BACKUP_HOUR_UTC:-3}"
echo "backup: scheduled daily at $(printf '%02d' "$HOUR"):00 UTC"

while true; do
    now=$(date -u +%s)
    wait=$(( (HOUR * 3600 - now % 86400 + 86400) % 86400 ))
    [ "$wait" -eq 0 ] && wait=86400
    sleep "$wait"
    # A failed backup is reported by backup.sh itself; keep the loop alive so
    # tomorrow's run still happens.
    /usr/local/bin/backup.sh scheduled || true
done
