"""
Model Loader

Loads the SepsisAgent pretrained checkpoints exactly once and caches them.
Provides the singleton WorldModelBundle that all inference code uses.

Loading is done lazily (on first request) so that import time is fast and
failures are isolated from the rest of the application startup.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import torch
import torch.nn as nn

from .config import (
    ACT_DIM,
    ACTION_EMBED_DIM,
    DROPOUT,
    DYN_DIM,
    FEATURE_CONFIG_FILENAME,
    GRU_LAYERS,
    HIDDEN_DIM,
    MASK_DIM,
    OUTCOME_MODEL_FILENAME,
    SCALER_PARAMS_FILENAME,
    STATIC_DIM,
    STATIC_EMBED_DIM,
    STATE_MODEL_FILENAME,
    WORLDMODEL_DIR,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Neural network definitions (must match SepsisAgent training code exactly)
# ---------------------------------------------------------------------------


class SepsisStateModel(nn.Module):
    """GRU-based state-transition model (Gaussian output)."""

    def __init__(
        self, dyn_dim, mask_dim, static_dim, act_dim,
        hidden=128, n_layers=2, dropout=0.2,
        static_embed=32, act_embed=32,
    ):
        super().__init__()
        self.static_embed = nn.Linear(static_dim, static_embed)
        self.act_embed    = nn.Linear(act_dim, act_embed)
        input_dim = dyn_dim + mask_dim + static_embed + act_embed
        self.gru = nn.GRU(
            input_dim, hidden, num_layers=n_layers,
            batch_first=True,
            dropout=dropout if n_layers > 1 else 0,
        )
        self.vent_head = nn.Sequential(
            nn.Linear(hidden, 64), nn.ReLU(), nn.Linear(64, 1)
        )
        self.trans_pre = nn.Sequential(
            nn.Linear(hidden + 1, hidden), nn.ReLU(), nn.Dropout(dropout)
        )
        self.mu_head        = nn.Linear(hidden, dyn_dim)
        self.log_sigma_head = nn.Linear(hidden, dyn_dim)

    def forward(self, obs, mask, stat, act):
        B, T, _ = obs.shape
        stat_e = self.static_embed(stat).unsqueeze(1).expand(-1, T, -1)
        act_e  = self.act_embed(act)
        x = torch.cat([obs, mask, stat_e, act_e], dim=2)
        h, _ = self.gru(x)
        h_last = h[:, -1, :]
        vent_logits = self.vent_head(h_last)
        vent_pred   = torch.sigmoid(vent_logits)
        h_aug = torch.cat([h_last, vent_pred], dim=1)
        h_pre = self.trans_pre(h_aug)
        mu        = self.mu_head(h_pre)
        log_sigma = self.log_sigma_head(h_pre)
        return mu, log_sigma, vent_logits

    def sample(self, mu, log_sigma):
        sigma = torch.exp(log_sigma)
        eps   = torch.randn_like(sigma)
        return mu + eps * sigma


class OutcomeModel(nn.Module):
    """GRU-based 90-day mortality prediction model."""

    def __init__(
        self, dyn_dim, mask_dim, static_dim, act_dim,
        hidden=128, n_layers=2, dropout=0.2,
        static_embed=32, act_embed=32,
    ):
        super().__init__()
        self.static_embed = nn.Linear(static_dim, static_embed)
        self.act_embed    = nn.Linear(act_dim, act_embed)
        input_dim = dyn_dim + mask_dim + static_embed + act_embed
        self.gru = nn.GRU(
            input_dim, hidden, num_layers=n_layers,
            batch_first=True,
            dropout=dropout if n_layers > 1 else 0,
        )
        self.outcome_head = nn.Sequential(
            nn.Linear(hidden, 64), nn.ReLU(),
            nn.Dropout(dropout), nn.Linear(64, 1)
        )

    def forward(self, obs, mask, stat, act):
        B, T, _ = obs.shape
        stat_e = self.static_embed(stat).unsqueeze(1).expand(-1, T, -1)
        act_e  = self.act_embed(act)
        x = torch.cat([obs, mask, stat_e, act_e], dim=2)
        h, _ = self.gru(x)
        h_last = h[:, -1, :]
        logits = self.outcome_head(h_last).squeeze(-1)
        return logits


# ---------------------------------------------------------------------------
# Bundle dataclass
# ---------------------------------------------------------------------------


@dataclass
class WorldModelBundle:
    """
    Loaded models + configuration, ready for inference.
    All models are in eval() mode on the selected device.
    """

    state_model:    SepsisStateModel
    outcome_model:  OutcomeModel
    scaler_params:  dict
    feature_config: dict
    device:         torch.device
    model_dir:      str
    is_loaded:      bool = True


# ---------------------------------------------------------------------------
# Singleton loader
# ---------------------------------------------------------------------------

_lock   = threading.Lock()
_bundle: Optional[WorldModelBundle] = None
_load_error: Optional[str] = None


def _build_model_kwargs() -> dict:
    return {
        "dyn_dim":      DYN_DIM,
        "mask_dim":     MASK_DIM,
        "static_dim":   STATIC_DIM,
        "act_dim":      ACT_DIM,
        "hidden":       HIDDEN_DIM,
        "n_layers":     GRU_LAYERS,
        "dropout":      DROPOUT,
        "static_embed": STATIC_EMBED_DIM,
        "act_embed":    ACTION_EMBED_DIM,
    }


def load_world_model(model_dir: Optional[str] = None) -> WorldModelBundle:
    """
    Load (or return cached) WorldModelBundle.

    Parameters
    ----------
    model_dir : str, optional
        Override the default checkpoint directory.

    Raises
    ------
    RuntimeError
        If checkpoints are missing or corrupt.
    """
    global _bundle, _load_error

    with _lock:
        if _bundle is not None:
            return _bundle

        if _load_error is not None:
            raise RuntimeError(f"World Model failed to load previously: {_load_error}")

        directory = model_dir or WORLDMODEL_DIR
        dirpath   = Path(directory)

        try:
            _bundle = _load_from_dir(dirpath)
            logger.info(f"World Model loaded from {directory} on device={_bundle.device}")
            return _bundle
        except Exception as exc:
            _load_error = str(exc)
            logger.error(f"World Model load failed: {exc}", exc_info=True)
            raise RuntimeError(f"World Model load failed: {exc}") from exc


def _load_from_dir(dirpath: Path) -> WorldModelBundle:
    # --- Validate directory ---
    if not dirpath.exists():
        raise FileNotFoundError(
            f"World Model directory not found: {dirpath}\n"
            f"Copy the SepsisAgent worldmodel/ folder here or set "
            f"SEPSENSE_WORLDMODEL_DIR to its location."
        )

    required_files = [
        STATE_MODEL_FILENAME,
        OUTCOME_MODEL_FILENAME,
        SCALER_PARAMS_FILENAME,
        FEATURE_CONFIG_FILENAME,
    ]
    for fname in required_files:
        if not (dirpath / fname).exists():
            raise FileNotFoundError(
                f"Required file missing from {dirpath}: {fname}"
            )

    # --- Device selection ---
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logger.info(f"Inference device: {device}")

    # --- Load configuration files ---
    with open(dirpath / SCALER_PARAMS_FILENAME) as f:
        scaler_params = json.load(f)

    with open(dirpath / FEATURE_CONFIG_FILENAME) as f:
        feature_config = json.load(f)

    # --- Validate feature config consistency ---
    wm_dyn_cols = feature_config.get("dynamic_cols", [])
    if len(wm_dyn_cols) != DYN_DIM:
        raise ValueError(
            f"episode_feature_config.json has {len(wm_dyn_cols)} dynamic_cols; "
            f"expected {DYN_DIM}.  Checkpoint incompatible with this adapter."
        )

    # --- Load state model ---
    kwargs = _build_model_kwargs()
    state_model = SepsisStateModel(**kwargs).to(device)
    state_path  = dirpath / STATE_MODEL_FILENAME
    state_dict  = torch.load(str(state_path), map_location=device, weights_only=True)
    state_model.load_state_dict(state_dict)
    state_model.eval()
    logger.info(f"State model loaded: {state_path}")

    # --- Load outcome model ---
    outcome_model = OutcomeModel(**kwargs).to(device)
    outcome_path  = dirpath / OUTCOME_MODEL_FILENAME
    outcome_dict  = torch.load(str(outcome_path), map_location=device, weights_only=True)
    outcome_model.load_state_dict(outcome_dict)
    outcome_model.eval()
    logger.info(f"Outcome model loaded: {outcome_path}")

    return WorldModelBundle(
        state_model=state_model,
        outcome_model=outcome_model,
        scaler_params=scaler_params,
        feature_config=feature_config,
        device=device,
        model_dir=str(dirpath),
    )


def is_model_available() -> bool:
    """Return True if the bundle is already loaded (no loading side-effect)."""
    return _bundle is not None and _bundle.is_loaded


def get_model_error() -> Optional[str]:
    """Return the last load error message, or None if loading succeeded."""
    return _load_error


def reset_for_testing(bundle: Optional[WorldModelBundle] = None) -> None:
    """
    Test helper: replace or clear the cached bundle.
    Should never be called in production code.
    """
    global _bundle, _load_error
    with _lock:
        _bundle     = bundle
        _load_error = None
