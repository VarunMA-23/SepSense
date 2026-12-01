"""
Tests for Model Loader

Verifies:
  - Checkpoint loading succeeds when files exist
  - Correct model architecture (input/output dimensions)
  - CPU inference execution
  - Missing checkpoint raises FileNotFoundError
  - Singleton caching (loaded only once)
"""

import sys
from pathlib import Path

import numpy as np
import pytest
import torch

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))

WORLDMODEL_DIR = _REPO / "SepsisAgent-main" / "worldmodel"

from ml.world_model.config import ACT_DIM, DYN_DIM, MASK_DIM, STATIC_DIM
from ml.world_model.model_loader import (
    WorldModelBundle,
    load_world_model,
    reset_for_testing,
)


@pytest.fixture(autouse=True)
def clear_singleton():
    """Clear the global singleton before every test."""
    reset_for_testing(None)
    yield
    reset_for_testing(None)


@pytest.fixture
def model_dir():
    if not WORLDMODEL_DIR.exists():
        pytest.skip(f"World Model directory not found: {WORLDMODEL_DIR}")
    required = [
        "state_model_log.pt",
        "outcome.pt",
        "scaler_params_log.json",
        "episode_feature_config.json",
    ]
    for f in required:
        if not (WORLDMODEL_DIR / f).exists():
            pytest.skip(f"Missing checkpoint file: {f}")
    return str(WORLDMODEL_DIR)


class TestCheckpointLoading:
    def test_loads_successfully(self, model_dir):
        bundle = load_world_model(model_dir)
        assert bundle.is_loaded
        assert bundle.state_model is not None
        assert bundle.outcome_model is not None

    def test_models_in_eval_mode(self, model_dir):
        bundle = load_world_model(model_dir)
        assert not bundle.state_model.training
        assert not bundle.outcome_model.training

    def test_device_is_cpu_or_cuda(self, model_dir):
        bundle = load_world_model(model_dir)
        assert bundle.device.type in ("cpu", "cuda")

    def test_singleton_returns_same_bundle(self, model_dir):
        b1 = load_world_model(model_dir)
        b2 = load_world_model(model_dir)
        assert b1 is b2

    def test_missing_directory_raises(self):
        with pytest.raises((RuntimeError, FileNotFoundError)):
            load_world_model("/nonexistent/path/to/worldmodel")

    def test_scaler_params_loaded(self, model_dir):
        bundle = load_world_model(model_dir)
        assert "dyn_mean" in bundle.scaler_params
        assert len(bundle.scaler_params["dyn_mean"]) == DYN_DIM

    def test_feature_config_loaded(self, model_dir):
        bundle = load_world_model(model_dir)
        assert "dynamic_cols" in bundle.feature_config
        assert len(bundle.feature_config["dynamic_cols"]) == DYN_DIM


class TestStateModelForwardPass:
    def test_state_model_output_shape(self, model_dir):
        bundle = load_world_model(model_dir)
        T = 6  # state window
        obs  = torch.zeros(1, T, DYN_DIM)
        mask = torch.zeros(1, T, MASK_DIM)
        stat = torch.zeros(1, STATIC_DIM)
        act  = torch.zeros(1, T, ACT_DIM)
        with torch.no_grad():
            mu, log_sigma, vent_logits = bundle.state_model(obs, mask, stat, act)
        assert mu.shape        == (1, DYN_DIM)
        assert log_sigma.shape == (1, DYN_DIM)
        assert vent_logits.shape == (1, 1)

    def test_state_model_vent_prob_range(self, model_dir):
        bundle = load_world_model(model_dir)
        T = 6
        obs  = torch.randn(1, T, DYN_DIM)
        mask = torch.ones(1, T, MASK_DIM)
        stat = torch.randn(1, STATIC_DIM)
        act  = torch.zeros(1, T, ACT_DIM)
        act[0, :, 0] = 1.0
        with torch.no_grad():
            _, _, vent_logits = bundle.state_model(obs, mask, stat, act)
        vent_prob = torch.sigmoid(vent_logits).item()
        assert 0.0 <= vent_prob <= 1.0


class TestOutcomeModelForwardPass:
    def test_outcome_model_output_shape(self, model_dir):
        bundle = load_world_model(model_dir)
        T = 12  # outcome window
        obs  = torch.zeros(1, T, DYN_DIM)
        mask = torch.zeros(1, T, MASK_DIM)
        stat = torch.zeros(1, STATIC_DIM)
        act  = torch.zeros(1, T, ACT_DIM)
        with torch.no_grad():
            logits = bundle.outcome_model(obs, mask, stat, act)
        assert logits.shape == (1,) or logits.shape == torch.Size([1])

    def test_outcome_prob_range(self, model_dir):
        bundle = load_world_model(model_dir)
        T = 12
        obs  = torch.randn(1, T, DYN_DIM)
        mask = torch.ones(1, T, MASK_DIM)
        stat = torch.randn(1, STATIC_DIM)
        act  = torch.zeros(1, T, ACT_DIM)
        act[0, :, 0] = 1.0
        with torch.no_grad():
            logits = bundle.outcome_model(obs, mask, stat, act)
            prob   = torch.sigmoid(logits).item()
        assert 0.0 <= prob <= 1.0
