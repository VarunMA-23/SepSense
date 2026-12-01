#!/usr/bin/env bash
# Stop SepSense local stack: backend (8000), producer (9001).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
"$ROOT/scripts/stop-backend.sh" 2>/dev/null || true
pkill -9 -f 'uvicorn producer_service.main:app' 2>/dev/null || true
sleep 1
if lsof -tiTCP:9001 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port 9001 still in use:"
  lsof -iTCP:9001 -sTCP:LISTEN -P -n
  exit 1
fi
echo "Producer stopped (port 9001 free)."