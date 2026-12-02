#!/usr/bin/env bash
# Stable local backend (no --reload; reload can crash with XGBoost + PyTorch on macOS).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if lsof -tiTCP:8000 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "ERROR: port 8000 is already in use (multiple backends break Kafka vitals/SSE)." >&2
  echo "Run: ./scripts/stop-backend.sh" >&2
  lsof -iTCP:8000 -sTCP:LISTEN -P -n >&2 || true
  exit 1
fi

export PYTHONFAULTHANDLER=1
export SEPSENSE_KAFKA_LIVE_ONLY="${SEPSENSE_KAFKA_LIVE_ONLY:-true}"
export SEPSENSE_KAFKA_OFFSET_RESET="${SEPSENSE_KAFKA_OFFSET_RESET:-latest}"

if [[ "${SEPSENSE_PRELOAD_MODELS:-}" =~ ^(1|true|yes)$ ]]; then
  echo "SEPSENSE_PRELOAD_MODELS set — verifying weights before uvicorn..."
  .venv/bin/python scripts/preload-world-models.py
fi

exec .venv/bin/uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
