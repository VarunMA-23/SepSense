#!/usr/bin/env bash
# Stop all local FastAPI backend + World Model worker processes.
set -euo pipefail
pkill -9 -f 'uvicorn backend.api.main:app' 2>/dev/null || true
pkill -9 -f 'ml.world_model.isolated_worker' 2>/dev/null || true
sleep 2
if lsof -tiTCP:8000 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port 8000 still in use:"
  lsof -iTCP:8000 -sTCP:LISTEN -P -n
  exit 1
fi
echo "Backend stopped (port 8000 free)."