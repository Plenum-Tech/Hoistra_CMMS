#!/bin/sh
# Start the CMMS in the foreground.
#
#   scripts/serve.sh local   http://127.0.0.1:8710  local example data, local sign-in (settings from .env)
#   scripts/serve.sh live    http://127.0.0.1:8720  Hoistra's shared database and Hoistra sign-in. SAVES CHANGES THERE.
#   CMMS_READ_ONLY=true scripts/serve.sh live       the same, with every write refused
#
# live takes the database address from Hoistra's own .env (HOISTRA_ENV) and never prints it, and needs
# Hoistra's ops-intelligence service running (OPERATIONS_INTELLIGENCE_BASE_URL) for sign-in, and its orchestrator
# (CMMS_ORCHESTRATOR_URL, port 8008) for Ask Hoistra. scripts/hoistra.sh starts both.
# Ports 8711 and 8712 belong to the e2e tests.
set -eu
cd "$(dirname "$0")/.."
case "${1:-}" in
  local)
    set -a; . ./.env; set +a
    case "$CMMS_DATABASE_URL" in *127.0.0.1:55432/*|*localhost:55432/*) ;; *) echo "Refusing: .env does not point at the local database." >&2; exit 1;; esac
    case "$CMMS_FILES_DIR" in /*) ;; *) CMMS_FILES_DIR="$PWD/$CMMS_FILES_DIR"; export CMMS_FILES_DIR;; esac
    port=8710 ;;
  live)
    env_file="${HOISTRA_ENV:-../Hoistra_Plenum/.env}"
    CMMS_DATABASE_URL=$(sed -n 's/^PLENUM_DB_DSN=//p' "$env_file" | head -1)
    [ -n "$CMMS_DATABASE_URL" ] || { echo "No PLENUM_DB_DSN in $env_file" >&2; exit 1; }
    CMMS_JWT_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')  # required by config, not used with Hoistra sign-in
    export CMMS_DATABASE_URL CMMS_JWT_SECRET CMMS_AUTH_MODE=hoistra
    export CMMS_READ_ONLY="${CMMS_READ_ONLY:-false}" CMMS_FILES_DIR="$PWD/.data/files-live"
    # Above this a purchase order waits for a facility manager. Set CMMS_PO_APPROVAL_LIMIT to change it.
    export CMMS_PO_APPROVAL_LIMIT="${CMMS_PO_APPROVAL_LIMIT:-2000}"
    # CMMS_SHARE_FILES=true also puts files in Hoistra's Azure storage, in a private container, so they open in Hoistra.
    if [ "${CMMS_SHARE_FILES:-false}" = true ]; then
      CMMS_BLOB_CONNECTION=$(sed -n 's/^AZURE_STORAGE_CONNECTION_STRING=//p' "$(dirname "$env_file")/apps/backend/.env" | head -1)
      export CMMS_BLOB_CONNECTION
    fi
    export OPERATIONS_INTELLIGENCE_BASE_URL="${OPERATIONS_INTELLIGENCE_BASE_URL:-http://127.0.0.1:8009}"
    port=8720 ;;
  *) echo "Usage: scripts/serve.sh local|live" >&2; exit 2 ;;
esac
cd backend
exec uv run --python 3.12 uvicorn app.main:app --host 127.0.0.1 --port "$port"
