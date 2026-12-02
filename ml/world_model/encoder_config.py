"""Feature flag for SepDreamer Encoder Simulator (separate from GRU World Model)."""

from __future__ import annotations

import os


def encoder_simulator_mode() -> str:
    """
    false / 0 / no     -> disabled (no SepDreamer load, API returns 503)
    true / 1 / yes     -> enabled (preload wm_*.pt in background at API startup)
    lazy / on-demand   -> service registered; load on first encoder API call
    """
    v = os.getenv("SEPSENSE_ENCODER_SIMULATOR_ENABLED", "false").strip().lower()
    if v in ("lazy", "on-demand", "ondemand"):
        return "lazy"
    if v in ("1", "true", "yes"):
        return "enabled"
    return "disabled"


def encoder_simulator_active() -> bool:
    return encoder_simulator_mode() != "disabled"
