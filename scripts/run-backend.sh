#!/usr/bin/env bash
# Stable local backend (no --reload; reload can crash with XGBoost + PyTorch on macOS).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PYTHONFAULTHANDLER=1
exec .venv/bin/uvicorn backend.api.main:app --host 127.0.0.1 --port 8000