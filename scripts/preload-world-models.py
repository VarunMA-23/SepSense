#!/usr/bin/env python3
"""Load GRU World Model + optional SepDreamer encoder (verify paths, warm PyTorch). Exits before uvicorn."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def _want_encoder() -> bool:
    from ml.world_model.encoder_config import encoder_simulator_active

    return encoder_simulator_active()


async def main() -> int:
    from ml.world_model.encoder_simulator import EncoderSimulatorService
    from ml.world_model.service import WorldModelService

    t0 = time.monotonic()
    print("Pre-loading GRU World Model…")
    wm = WorldModelService()
    await wm.initialize()
    gru_ok = wm.is_available
    print(f"  GRU: {'OK' if gru_ok else 'checkpoints missing'} ({time.monotonic() - t0:.1f}s)")

    if _want_encoder():
        print("Pre-loading SepDreamer Encoder Simulator (wm_*.pt)…")
        enc = EncoderSimulatorService(shared_state_store=wm._state_store)
        t1 = time.monotonic()
        await enc.ensure_initialized()
        enc_ok = enc.is_available
        name = enc._ckpt_path.name if enc._ckpt_path else "n/a"
        print(f"  Encoder: {'OK' if enc_ok else 'failed'} {name} ({time.monotonic() - t1:.1f}s)")
        if not enc_ok:
            print("  Hint: SepDreamer-main/ and wm_200.pt under logs/", file=sys.stderr)
            return 1
    else:
        print("Skipping SepDreamer (SEPSENSE_ENCODER_SIMULATOR_ENABLED=false).")

    print(f"Done in {time.monotonic() - t0:.1f}s — start backend: ./scripts/run-backend.sh")
    return 0 if gru_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
