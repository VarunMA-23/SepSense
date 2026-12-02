#!/usr/bin/env bash
# Verify / warm-load World Model weights before starting the API (separate process).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
exec .venv/bin/python scripts/preload-world-models.py
