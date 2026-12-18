#!/usr/bin/env bash
# Run the four synthetic services natively (Linux/macOS/WSL) instead of in Docker.
# Requires: services package installed (pip install -e services), PostgreSQL and Redis reachable.
# Usage: scripts/run_services_native.sh start|stop
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN_DIR="${OPSLENS_RUN_DIR:-$ROOT/.run}"
mkdir -p "$RUN_DIR"

export REDIS_URL="${SHOP_REDIS_URL:-redis://127.0.0.1:6379/0}"
export USER_SERVICE_URL=http://127.0.0.1:8101 PAYMENT_SERVICE_URL=http://127.0.0.1:8103

start_one() {
  local name="$1" module="$2" port="$3"; shift 3
  env SERVICE_NAME="$name" "$@" uvicorn "opslens_services.${module}.app:app" --host 127.0.0.1 --port "$port" --no-access-log \
    >"$RUN_DIR/$name.log" 2>&1 &
  echo $! >"$RUN_DIR/$name.pid"
  echo "started $name on :$port (pid $!)"
}

case "${1:-start}" in
  start)
    : "${SHOP_DATABASE_URL:?set SHOP_DATABASE_URL, e.g. postgresql+asyncpg://shop_app:PASS@127.0.0.1:5432/shop}"
    export DATABASE_URL="$SHOP_DATABASE_URL"
    start_one user-service user_service 8101
    start_one payment-service payment_service 8103 DB_POOL_SIZE=5 DB_MAX_OVERFLOW=0 DB_POOL_TIMEOUT_SECONDS=2
    sleep 2
    start_one order-service order_service 8102
    start_one payment-worker payment_worker 8104
    ;;
  stop)
    for f in "$RUN_DIR"/*.pid; do
      [ -e "$f" ] || continue
      kill "$(cat "$f")" 2>/dev/null || true
      rm -f "$f"
    done
    echo "stopped"
    ;;
  *) echo "usage: $0 start|stop"; exit 2 ;;
esac
