"""
State Transition Model

Wraps the SepsisStateModel for single-step next-state prediction.
Accepts already-prepared window arrays and returns a predicted observation
vector in normalized space plus a ventilation probability.
"""

from __future__ import annotations

import logging

import numpy as np
import torch

from .model_loader import WorldModelBundle

logger = logging.getLogger(__name__)


def predict_next_state(
    bundle: WorldModelBundle,
    obs_window:    np.ndarray,   # (window, DYN_DIM)
    mask_window:   np.ndarray,   # (window, MASK_DIM)
    static_vec:    np.ndarray,   # (STATIC_DIM,)
    action_window: np.ndarray,   # (window, ACT_DIM)
    deterministic: bool = False,
) -> tuple[np.ndarray, float]:
    """
    Predict the next clinical state using the pretrained GRU state model.

    Parameters
    ----------
    bundle : WorldModelBundle
        Loaded model bundle.
    obs_window : ndarray (STATE_WINDOW_SIZE, DYN_DIM)
        Recent observation history (normalized).
    mask_window : ndarray (STATE_WINDOW_SIZE, MASK_DIM)
        Corresponding observation masks.
    static_vec : ndarray (STATIC_DIM,)
        Patient static features (normalized).
    action_window : ndarray (STATE_WINDOW_SIZE, ACT_DIM)
        Action taken at each historical step.
    deterministic : bool
        If True, return the mean prediction (mu) instead of a sample.
        Use deterministic=True for counterfactual comparison to reduce noise.

    Returns
    -------
    next_obs : ndarray (DYN_DIM,) normalized
    vent_prob : float  [0, 1]
    """
    device = bundle.device
    model  = bundle.state_model

    with torch.no_grad():
        obs  = torch.FloatTensor(obs_window).unsqueeze(0).to(device)   # (1, T, D)
        mask = torch.FloatTensor(mask_window).unsqueeze(0).to(device)
        stat = torch.FloatTensor(static_vec).unsqueeze(0).to(device)   # (1, S)
        act  = torch.FloatTensor(action_window).unsqueeze(0).to(device)

        mu, log_sigma, vent_logits = model(obs, mask, stat, act)

        if deterministic:
            next_obs_t = mu
        else:
            next_obs_t = model.sample(mu, log_sigma)

        vent_prob = torch.sigmoid(vent_logits).item()

    return next_obs_t.cpu().numpy()[0], float(vent_prob)
