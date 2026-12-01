#!/usr/bin/env bash
# Start producer (:9001) and backend (:8000). Run from repo root; requires .venv + Docker Redpanda.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if lsof -tiTCP:9001 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Producer already listening on 9001"
else
  nohup .venv/bin/uvicorn producer_service.main:app --host 127.0.0.1 --port 9001 \
    >>"$ROOT/_data/logs/producer.log" 2>&1 &
  echo "Producer starting on :9001 (log: _data/logs/producer.log)"
fi

sleep 2
if lsof -tiTCP:8000 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Backend already listening on 8000"
  exit 0
fi
export PYTHONFAULTHANDLER=1
export SEPSENSE_KAFKA_LIVE_ONLY="${SEPSENSE_KAFKA_LIVE_ONLY:-true}"
export SEPSENSE_KAFKA_OFFSET_RESET="${SEPSENSE_KAFKA_OFFSET_RESET:-latest}"
exec .venv/bin/uvicorn backend.api.main:app --host 127.0.0.1 --port 8000