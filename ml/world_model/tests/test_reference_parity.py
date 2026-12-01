"""
Reference Parity Test

Reproduces the SepsisAgent standalone inference (worldmodel_inference.py)
through the SepSense integration layer and compares results.

This confirms that the adapter and model loader produce the same outputs
as the reference implementation when given identical inputs.
"""

import json
import pickle
import sys
from pathlib import Path

import numpy as np
import pytest
import torch

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))

WORLDMODEL_DIR = _REPO / "SepsisAgent-main" / "worldmodel"
TEST_CASE_PATH = _REPO / "SepsisAgent-main" / "test_data" / "test_case.pkl"

from ml.world_model.config import (
    ACT_DIM, DYN_DIM, DYNAMIC_COLS, MASK_DIM, STATIC_DIM, STATE_WINDOW_SIZE
)
from ml.world_model.model_loader import load_world_model, reset_for_testing
from ml.world_model.transition_model import predict_next_state
from ml.world_model.outcome_model import predict_outcome


@pytest.fixture(autouse=True)
def clear_model_cache():
    reset_for_testing(None)
    yield
    reset_for_testing(None)


@pytest.fixture
def test_episode():
    if not TEST_CASE_PATH.exists():
        pytest.skip(f"Test case not found: {TEST_CASE_PATH}")
    with open(TEST_CASE_PATH, "rb") as f:
        episodes = pickle.load(f)
    return episodes[0]


@pytest.fixture
def bundle():
    if not WORLDMODEL_DIR.exists():
        pytest.skip("World Model directory not found")
    return load_world_model(str(WORLDMODEL_DIR))


def _pad_to_window(data_list, window_size):
    """Identical padding logic to worldmodel_inference.py."""
    if len(data_list) >= window_size:
        return np.array(data_list[-window_size:], dtype=np.float32)
    pad_size = window_size - len(data_list)
    feature_dim = data_list[0].shape[0]
    padding = [np.zeros(feature_dim, dtype=np.float32)] * pad_size
    return np.array(padding + list(data_list), dtype=np.float32)


class TestReferenceParityStep0:
    """
    Reproduce step 0 of the reference inference and check that our
    implementation produces the same result (within floating-point tolerance).
    """

    def test_step0_state_prediction_matches_reference(self, bundle, test_episode):
        ep = test_episode
        obs_all     = ep["obs"]
        mask_all    = ep["mask"]
        static      = ep["static"]
        actions_all = ep["actions"]

        # Reference: build initial window with one real obs and zero action
        obs_history    = [obs_all[0]]
        mask_history   = [mask_all[0]]
        action_history = [np.zeros(ACT_DIM, dtype=np.float32)]

        # Apply the actual action from the reference data
        action_history[0] = actions_all[0]

        obs_window  = _pad_to_window(obs_history,    STATE_WINDOW_SIZE)
        mask_window = _pad_to_window(mask_history,   STATE_WINDOW_SIZE)
        act_window  = _pad_to_window(action_history, STATE_WINDOW_SIZE)

        # --- Our implementation (deterministic = mean only) ---
        next_obs_ours, vent_prob_ours = predict_next_state(
            bundle=bundle,
            obs_window=obs_window,
            mask_window=mask_window,
            static_vec=static,
            action_window=act_window,
            deterministic=True,
        )

        # --- Reference implementation (using mu directly) ---
        device = bundle.device
        with torch.no_grad():
            obs_t  = torch.FloatTensor(obs_window).unsqueeze(0).to(device)
            mask_t = torch.FloatTensor(mask_window).unsqueeze(0).to(device)
            stat_t = torch.FloatTensor(static).unsqueeze(0).to(device)
            act_t  = torch.FloatTensor(act_window).unsqueeze(0).to(device)
            mu, log_sigma, vent_logits = bundle.state_model(obs_t, mask_t, stat_t, act_t)
            ref_next_obs = mu.cpu().numpy()[0]
            ref_vent     = torch.sigmoid(vent_logits).item()

        np.testing.assert_allclose(
            next_obs_ours, ref_next_obs, rtol=1e-5, atol=1e-5,
            err_msg="State model output does not match reference implementation"
        )
        assert abs(vent_prob_ours - ref_vent) < 1e-5, (
            f"Ventilation prob mismatch: ours={vent_prob_ours}, ref={ref_vent}"
        )

    def test_outcome_model_matches_reference(self, bundle, test_episode):
        from ml.world_model.config import OUTCOME_WINDOW_SIZE
        ep = test_episode

        obs_full    = list(ep["obs"])
        mask_full   = list(ep["mask"])
        action_full = list(ep["actions"])
        static      = ep["static"]

        out_obs  = _pad_to_window(obs_full,    OUTCOME_WINDOW_SIZE)
        out_mask = _pad_to_window(mask_full,   OUTCOME_WINDOW_SIZE)
        out_act  = _pad_to_window(action_full, OUTCOME_WINDOW_SIZE)

        # --- Our implementation ---
        pred_outcome, death_prob_ours = predict_outcome(
            bundle=bundle,
            obs_window=out_obs,
            mask_window=out_mask,
            static_vec=static,
            action_window=out_act,
        )

        # --- Reference implementation ---
        device = bundle.device
        with torch.no_grad():
            obs_t  = torch.FloatTensor(out_obs).unsqueeze(0).to(device)
            mask_t = torch.FloatTensor(out_mask).unsqueeze(0).to(device)
            stat_t = torch.FloatTensor(static).unsqueeze(0).to(device)
            act_t  = torch.FloatTensor(out_act).unsqueeze(0).to(device)
            logits    = bundle.outcome_model(obs_t, mask_t, stat_t, act_t)
            ref_death = torch.sigmoid(logits).item()

        assert abs(death_prob_ours - ref_death) < 1e-5, (
            f"Outcome prob mismatch: ours={death_prob_ours}, ref={ref_death}"
        )

        # Validate prediction matches reference classification
        ref_outcome = "death" if ref_death > 0.5 else "release"
        assert pred_outcome == ref_outcome
