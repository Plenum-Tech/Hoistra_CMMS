#!/bin/sh
# Rebuild the LOCAL development database (docker compose service "db", port 55432) from scratch:
# the UDR table structure, then the example company. Never points anywhere else.
set -eu
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
case "$CMMS_DATABASE_URL" in *127.0.0.1:55432/*|*localhost:55432/*) ;; *) echo "Refusing: CMMS_DATABASE_URL is not the local database." >&2; exit 1;; esac
docker compose exec -T db psql -U cmms -d postgres -q -c "DROP DATABASE IF EXISTS cmms WITH (FORCE)" -c "CREATE DATABASE cmms"
docker compose exec -T db psql -U cmms -d cmms -q -v ON_ERROR_STOP=1 < backend/tests/fixtures/udr_schema.sql
rm -rf .data/files
cd backend && uv run --python 3.12 python -m app.seed
