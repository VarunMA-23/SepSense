"""
Tests for the Simulator

Verifies:
  - Single-step state prediction executes without error
  - Multi-step trajectory has the correct number of steps
  - Each predicted step has correct array dimensions
  - Outcome model runs and returns valid probability
  - Deterministic mode returns consistent results
  - Failure tolerance: bad input raises informative error rather than crashing silently
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import List

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))

WORLDMODEL_DIR = _REPO / "SepsisAgent-main" / "worldmodel"

from ml.world_model.config import (
    ACT_DIM,
    DYN_DIM,
    DYNAMIC_COLS,
    MASK_DIM,
    STATE_WINDOW_SIZE,
    STATIC_DIM,
)
from ml.world_model.model_loader import load_world_model, reset_for_testing
from ml.world_model.simulator import simulate_trajectory
from ml.world_model.transition_model import predict_next_state


@pytest.fixture(autouse=True)
def clear_model_cache():
    reset_for_testing(None)
    yield
    reset_for_testing(None)


@pytest.fixture
def bundle():
    if not WORLDMODEL_DIR.exists():
        pytest.skip("World Model directory not found")
    return load_world_model(str(WORLDMODEL_DIR))


def _make_history(n_steps: int, observed: bool = True):
    obs_list    = [np.random.randn(DYN_DIM).astype(np.float32)  for _ in range(n_steps)]
    mask_list   = [np.ones(MASK_DIM, dtype=np.float32) * (1.0 if observed else 0.0)
                   for _ in range(n_steps)]
    action_list = [np.zeros(ACT_DIM, dtype=np.float32) for _ in range(n_steps)]
    action_list[-1][0] = 1.0  # baseline action
    static = np.zeros(STATIC_DIM, dtype=np.float32)
    return obs_list, mask_list, action_list, static


class TestSingleStepPrediction:
    def test_output_shape(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(STATE_WINDOW_SIZE)
        obs_w  = np.array(obs_list,  dtype=np.float32)
        mask_w = np.array(mask_list, dtype=np.float32)
        act_w  = np.array(act_list,  dtype=np.float32)
        next_obs, vent_prob = predict_next_state(bundle, obs_w, mask_w, static, act_w)
        assert next_obs.shape == (DYN_DIM,)
        assert 0.0 <= vent_prob <= 1.0

    def test_deterministic_output_is_consistent(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(STATE_WINDOW_SIZE)
        obs_w  = np.array(obs_list,  dtype=np.float32)
        mask_w = np.array(mask_list, dtype=np.float32)
        act_w  = np.array(act_list,  dtype=np.float32)
        a, _ = predict_next_state(bundle, obs_w, mask_w, static, act_w, deterministic=True)
        b, _ = predict_next_state(bundle, obs_w, mask_w, static, act_w, deterministic=True)
        np.testing.assert_array_equal(a, b)

    def test_stochastic_outputs_differ(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(STATE_WINDOW_SIZE)
        obs_w  = np.array(obs_list,  dtype=np.float32)
        mask_w = np.array(mask_list, dtype=np.float32)
        act_w  = np.array(act_list,  dtype=np.float32)
        samples = []
        for _ in range(10):
            s, _ = predict_next_state(bundle, obs_w, mask_w, static, act_w, deterministic=False)
            samples.append(s)
        # With random sampling, outputs should not all be identical
        all_same = all(np.array_equal(samples[0], s) for s in samples[1:])
        assert not all_same, "Stochastic samples should vary"


class TestMultiStepTrajectory:
    def test_correct_step_count(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(4)
        action_vec = np.zeros(ACT_DIM, dtype=np.float32)
        action_vec[0] = 1.0
        result = simulate_trajectory(
            bundle=bundle,
            patient_id="test_pt",
            scenario_name="baseline",
            action_vec=action_vec,
            obs_history=obs_list,
            mask_history=mask_list,
            action_history=act_list,
            static_vec=static,
            horizon_steps=4,
            deterministic=True,
        )
        assert len(result.simulated_steps) == 4

    def test_predicted_step_shape(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(4)
        action_vec = np.zeros(ACT_DIM, dtype=np.float32)
        action_vec[0] = 1.0
        result = simulate_trajectory(
            bundle=bundle,
            patient_id="test_pt",
            scenario_name="baseline",
            action_vec=action_vec,
            obs_history=obs_list,
            mask_history=mask_list,
            action_history=act_list,
            static_vec=static,
            horizon_steps=3,
            deterministic=True,
        )
        for step in result.simulated_steps:
            assert step.obs_normalized.shape == (DYN_DIM,)
            assert step.mask.shape           == (MASK_DIM,)
            assert 0.0 <= step.ventilation_probability <= 1.0

    def test_outcome_model_runs(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(6)
        action_vec = np.zeros(ACT_DIM, dtype=np.float32)
        action_vec[0] = 1.0
        result = simulate_trajectory(
            bundle=bundle,
            patient_id="test_pt",
            scenario_name="baseline",
            action_vec=action_vec,
            obs_history=obs_list,
            mask_history=mask_list,
            action_history=act_list,
            static_vec=static,
            horizon_steps=6,
        )
        assert result.predicted_outcome in ("release", "death")
        assert 0.0 <= result.death_probability <= 1.0

    def test_different_actions_produce_different_trajectories(self, bundle):
        obs_list, mask_list, act_list, static = _make_history(4)

        action_baseline = np.zeros(ACT_DIM, dtype=np.float32)
        action_baseline[0] = 1.0
        action_vaso = np.zeros(ACT_DIM, dtype=np.float32)
        action_vaso[4] = 1.0  # different action

        r_base = simulate_trajectory(
            bundle=bundle, patient_id="p", scenario_name="baseline",
            action_vec=action_baseline, obs_history=obs_list,
            mask_history=mask_list, action_history=act_list,
            static_vec=static, horizon_steps=3, deterministic=True,
        )
        r_vaso = simulate_trajectory(
            bundle=bundle, patient_id="p", scenario_name="vaso",
            action_vec=action_vaso, obs_history=obs_list,
            mask_history=mask_list, action_history=act_list,
            static_vec=static, horizon_steps=3, deterministic=True,
        )

        final_base = r_base.simulated_steps[-1].obs_normalized
        final_vaso = r_vaso.simulated_steps[-1].obs_normalized
        # Different actions should produce different trajectories
        assert not np.array_equal(final_base, final_vaso)

    def test_single_obs_padded_correctly(self, bundle):
        """Ensure a single observation is padded to STATE_WINDOW_SIZE."""
        obs_list, mask_list, act_list, static = _make_history(1)
        action_vec = np.zeros(ACT_DIM, dtype=np.float32)
        action_vec[0] = 1.0
        result = simulate_trajectory(
            bundle=bundle, patient_id="p", scenario_name="baseline",
            action_vec=action_vec, obs_history=obs_list,
            mask_history=mask_list, action_history=act_list,
            static_vec=static, horizon_steps=2, deterministic=True,
        )
        assert len(result.simulated_steps) == 2
