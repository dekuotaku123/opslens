#!/usr/bin/env bash
# Linux/macOS/WSL equivalent of demo.ps1.
#   scripts/demo.sh [scenario|all] [live|deterministic_demo]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
API="${OPSLENS_API_URL:-http://127.0.0.1:8000}/api/v1"
PY="${PYTHON:-$ROOT/backend/.venv/bin/python}"
[ -x "$PY" ] || PY=python3
SCENARIO="${1:-payment-latency}"
MODE_ARGS=()
[ -n "${2:-}" ] && MODE_ARGS=(--mode "$2")

curl -fsS "$API/health" >/dev/null || { echo "OpsLens backend not reachable at $API"; exit 2; }
cleanup() { curl -fsS -X POST "$API/scenarios/payment-latency/reset" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM
"$PY" "$ROOT/scripts/run_scenario.py" --api "$API" --scenario "$SCENARIO" "${MODE_ARGS[@]}"
