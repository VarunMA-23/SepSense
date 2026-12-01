"""
Outcome Model

Wraps the SepsisAgent OutcomeModel for 90-day mortality prediction.
Uses the full available trajectory window (up to OUTCOME_WINDOW_SIZE steps).
"""

from __future__ import annotations

import logging
from typing import Literal, Tuple

import numpy as np
import torch

from .model_loader import WorldModelBundle

logger = logging.getLogger(__name__)


def predict_outcome(
    bundle:        WorldModelBundle,
    obs_window:    np.ndarray,   # (window, DYN_DIM)
    mask_window:   np.ndarray,   # (window, MASK_DIM)
    static_vec:    np.ndarray,   # (STATIC_DIM,)
    action_window: np.ndarray,   # (window, ACT_DIM)
) -> Tuple[Literal["release", "death"], float]:
    """
    Predict 90-day mortality from an observation trajectory.

    Parameters
    ----------
    bundle : WorldModelBundle
    obs_window    : (OUTCOME_WINDOW_SIZE, DYN_DIM)
    mask_window   : (OUTCOME_WINDOW_SIZE, MASK_DIM)
    static_vec    : (STATIC_DIM,)
    action_window : (OUTCOME_WINDOW_SIZE, ACT_DIM)

    Returns
    -------
    outcome : "release" or "death"
    death_probability : float [0, 1]
    """
    device = bundle.device
    model  = bundle.outcome_model

    with torch.no_grad():
        obs  = torch.FloatTensor(obs_window).unsqueeze(0).to(device)
        mask = torch.FloatTensor(mask_window).unsqueeze(0).to(device)
        stat = torch.FloatTensor(static_vec).unsqueeze(0).to(device)
        act  = torch.FloatTensor(action_window).unsqueeze(0).to(device)

        logits     = model(obs, mask, stat, act)
        death_prob = torch.sigmoid(logits).item()

    outcome: Literal["release", "death"] = "death" if death_prob > 0.5 else "release"
    return outcome, float(death_prob)
