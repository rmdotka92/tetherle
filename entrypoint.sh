#!/bin/sh
# Container entrypoint: bring the schema (Alembic, see migrate.py) up to date
# ONCE, then hand off to uvicorn. Doing this here (before the workers fork)
# avoids N workers racing on DDL at cold start. If a migration fails, set -e
# stops here and the old schema stays as it was (one transaction).
set -e

python migrate.py

# WEB_CONCURRENCY: worker count. Rule of thumb (2 * vCPU) + 1; default 4.
#   On a 1-vCPU box set WEB_CONCURRENCY=2 in .env.
# FORWARDED_ALLOW_IPS: which upstream may set X-Forwarded-*. "*" is acceptable
#   ONLY because docker-compose.yaml binds the published port to 127.0.0.1, so
#   the sole client is Caddy on the host. If you ever bind that port to a public
#   interface, narrow this to Caddy's source address.
# Logging: log_config.json makes uvicorn's own lines JSON too; no per-request
#   access log (observability.py writes failures, slow requests and a
#   per-minute traffic summary instead).
# --timeout-keep-alive: must outlast Caddy's idle upstream connections (2 min
#   by default), so Caddy is always the side that closes one. With uvicorn's
#   default of 5 s, a request Caddy sends on a connection uvicorn is closing
#   just then fails — and a POST (a guess) isn't retried. Found by the load
#   test (loadtest/README.md).
exec uvicorn app:app \
  --host 0.0.0.0 --port 8000 \
  --log-config log_config.json --no-access-log \
  --workers "${WEB_CONCURRENCY:-4}" \
  --timeout-keep-alive 130 \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}"
