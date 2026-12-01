"""
Trajectory Engine

Orchestrates trajectory simulation for a patient:
  1. Retrieves the patient's World Model state (observation history + static features).
  2. Encodes the requested action scenario.
  3. Runs the simulator.
  4. Denormalizes predicted values back to clinical units.
  5. Returns a structured TrajectoryResult.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

import numpy as np

from .config import DYNAMIC_COLS, STEP_HOURS
from .feature_adapter import FeatureAdapter
from .model_loader import WorldModelBundle
from .patient_state import WorldModelPatientState
from .schemas import PredictedStep, TrajectoryResult, InterventionScenario, InputQualityReport
from .simulator import simulate_trajectory
from .uncertainty import assess_input_quality

logger = logging.getLogger(__name__)

# Features to include in the PredictedStep output (subset of DYNAMIC_COLS)
_OUTPUT_FEATURES = [
    "heart_rate", "sysbp", "meanbp", "resp_rate", "spo2",
    "temp_c", "lactate", "creatinine", "platelet", "bilirubin_total",
    "pao2", "output_4hourly",
]


def build_trajectory(
    bundle:        WorldModelBundle,
    patient_state: WorldModelPatientState,
    scenario:      InterventionScenario,
    adapter:       FeatureAdapter,
    horizon_steps: int = 6,
    deterministic: bool = True,
) -> TrajectoryResult:
    """
    Run one-scenario trajectory simulation and return a structured result.

    Parameters
    ----------
    bundle : WorldModelBundle
    patient_state : WorldModelPatientState
        Must have at least one observation pushed.
    scenario : InterventionScenario
    adapter : FeatureAdapter
    horizon_steps : int
    deterministic : bool
        Use mean prediction for counterfactual comparison (reduces noise).

    Returns
    -------
    TrajectoryResult with fully denormalized predicted steps.
    """
    if patient_state.static_vec is None:
        raise ValueError(
            f"Patient {patient_state.patient_id} has no static features. "
            "Call push_static() before running trajectory."
        )

    if patient_state.observation_count == 0:
        raise ValueError(
            f"Patient {patient_state.patient_id} has no observation history."
        )

    # --- Encode action ---
    action_vec = adapter.encode_action(
        scenario.vasopressor_level, scenario.iv_fluid_level
    )

    # --- Extract history arrays ---
    records = list(patient_state.history)
    obs_history    = [r.obs_vec    for r in records]
    mask_history   = [r.mask_vec   for r in records]
    action_history = [r.action_vec for r in records]

    # --- Assess input quality before running ---
    quality = assess_input_quality(patient_state, adapter)

    # --- Run simulation ---
    sim = simulate_trajectory(
        bundle=bundle,
        patient_id=patient_state.patient_id,
        scenario_name=scenario.name,
        action_vec=action_vec,
        obs_history=obs_history,
        mask_history=mask_history,
        action_history=action_history,
        static_vec=patient_state.static_vec,
        horizon_steps=horizon_steps,
        deterministic=deterministic,
    )

    # --- Build historical observations for display ---
    historical_obs = _build_historical_dicts(records, adapter)

    # --- Denormalize predicted steps ---
    predicted_steps = []
    for ss in sim.simulated_steps:
        step = _denormalize_step(ss.step_index, ss, adapter)
        predicted_steps.append(step)

    result = TrajectoryResult(
        patient_id=patient_state.patient_id,
        scenario=scenario,
        horizon_steps=horizon_steps,
        historical_observations=historical_obs,
        predicted_steps=predicted_steps,
        predicted_outcome=sim.predicted_outcome,
        predicted_mortality_probability=sim.death_probability,
        input_quality=quality,
    )

    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _denormalize_step(
    step_index: int,
    ss,          # SimulatedStep
    adapter: FeatureAdapter,
) -> PredictedStep:
    """Convert a SimulatedStep (normalized) to a PredictedStep (clinical units)."""

    kwargs = dict(
        step_index=step_index,
        hours_ahead=float(step_index * STEP_HOURS),
        ventilation_probability=round(ss.ventilation_probability, 4),
    )

    for feat in _OUTPUT_FEATURES:
        idx = DYNAMIC_COLS.index(feat)
        raw_norm = float(ss.obs_normalized[idx])
        value    = adapter.denormalize(feat, raw_norm)
        # Map to PredictedStep field name (some differ)
        field_name = feat  # most are identical
        kwargs[field_name] = round(value, 3)

    return PredictedStep(**kwargs)


def _build_historical_dicts(records, adapter: FeatureAdapter) -> List[dict]:
    """
    Build a list of dicts representing the real historical observations
    in clinical units for the frontend display.
    """
    result = []
    for rec in records:
        entry = {
            "timestamp": rec.timestamp.isoformat(),
            "observation_type": "historical",
        }
        for feat in _OUTPUT_FEATURES:
            idx = DYNAMIC_COLS.index(feat)
            norm_val = float(rec.obs_vec[idx])
            # Only include if mask says it was actually observed
            if feat in ["output_4hourly"] or idx >= len(rec.mask_vec):
                observed = False
            else:
                observed = bool(rec.mask_vec[idx] > 0.5)

            if observed:
                entry[feat] = round(adapter.denormalize(feat, norm_val), 3)
            else:
                entry[feat] = None

        result.append(entry)
    return result
