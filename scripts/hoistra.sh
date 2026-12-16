#!/bin/sh
# Start the Hoistra services the live CMMS uses, against Hoistra's shared database, from Hoistra's own code.
#
#   scripts/hoistra.sh           start what is not running
#   scripts/hoistra.sh build     rebuild them from Hoistra's current code first
#   scripts/hoistra.sh stop      stop everything but sign-in
#
# Docker must be running. HOISTRA_DIR is Hoistra's folder (default ../Hoistra_Plenum).
set -eu
here="$(cd "$(dirname "$0")/.." && pwd)"
cd "${HOISTRA_DIR:-$here/../Hoistra_Plenum}"
run() { docker compose -f docker-compose.single-url.local.yml -f docker-compose.azure-safe.yml -f "$here/deploy/hoistra-for-cmms.yml" "$@"; }
services="svc-operations-intelligence svc-udr backend-app schema-mapper-app svc-deepagents"
case "${1:-start}" in
  build) run build $services ;;
  stop) run stop svc-deepagents schema-mapper-app backend-app svc-udr; exit 0 ;;
  start) ;;
  *) echo "Usage: scripts/hoistra.sh [build|stop]" >&2; exit 2 ;;
esac
run up -d --no-deps --no-recreate $services
