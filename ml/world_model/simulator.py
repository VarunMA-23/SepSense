"""
Multi-Step Trajectory Simulator

Implements the sequential simulation loop:

    Current patient state
           |
           v
    World Model (step 1)
           |
           v
    Predicted State T+1
           |
           v
    World Model (step 2)
           ...

At each step:
  - The predicted state from step t becomes the last observation for step t+1.
  - The observation mask for predicted states is set to all-ones (the model
    "fully observes" its own predicted state).
  - The same action (intervention scenario) is applied at every step.
  - The rolling window is maintained at STATE_WINDOW_SIZE entries.

This matches the reference SepsisAgent inference approach.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

import numpy as np

from .config import (
    ACT_DIM,
    DYN_DIM,
    DYNAMIC_COLS,
    MASK_COLS,
    MASK_DIM,
    OUTCOME_WINDOW_SIZE,
    STATE_WINDOW_SIZE,
    STEP_HOURS,
    URINE_IDX,
)
from .model_loader import WorldModelBundle
from .outcome_model import predict_outcome
from .transition_model import predict_next_state

logger = logging.getLogger(__name__)


@dataclass
class SimulatedStep:
    """One predicted future time-step."""

    step_index: int                   # 1-based
    hours_ahead: float
    obs_normalized: np.ndarray        # (DYN_DIM,) — still in normalized space
    mask: np.ndarray                  # (MASK_DIM,) all-ones for predicted steps
    ventilation_probability: float
    observation_type: str = "predicted"


@dataclass
class TrajectorySimulation:
    """
    Full multi-step simulation result for one scenario.

    Contains normalized arrays for downstream use (denormalization happens
    in the trajectory engine / service layer).
    """

    patient_id:   str
    scenario_name: str
    action_vec:   np.ndarray          # (ACT_DIM,) constant for all steps

    historical_obs:    List[np.ndarray]  # original history from patient state
    historical_masks:  List[np.ndarray]
    historical_actions: List[np.ndarray]

    simulated_steps: List[SimulatedStep] = field(default_factory=list)

    # Outcome prediction (over full OUTCOME_WINDOW_SIZE window)
    predicted_outcome: Optional[str]  = None
    death_probability: Optional[float] = None

    # Metadata
    generated_at: datetime = field(default_factory=datetime.utcnow)


def simulate_trajectory(
    bundle:         WorldModelBundle,
    patient_id:     str,
    scenario_name:  str,
    action_vec:     np.ndarray,        # (ACT_DIM,) for the target intervention
    obs_history:    List[np.ndarray],  # historical obs, chronological, normalized
    mask_history:   List[np.ndarray],  # corresponding masks
    action_history: List[np.ndarray],  # historical actions
    static_vec:     np.ndarray,        # (STATIC_DIM,)
    horizon_steps:  int = 6,
    deterministic:  bool = False,
) -> TrajectorySimulation:
    """
    Run multi-step forward simulation for one scenario.

    Parameters
    ----------
    bundle : WorldModelBundle
    patient_id : str
    scenario_name : str
    action_vec : (ACT_DIM,) one-hot for the hypothetical intervention
    obs_history : list of (DYN_DIM,) arrays  — real history
    mask_history : list of (MASK_DIM,) arrays
    action_history : list of (ACT_DIM,) arrays
    static_vec : (STATIC_DIM,)
    horizon_steps : int  1-12
    deterministic : bool  use mu instead of sample (reduces variance for comparison)

    Returns
    -------
    TrajectorySimulation
    """
    result = TrajectorySimulation(
        patient_id=patient_id,
        scenario_name=scenario_name,
        action_vec=action_vec,
        historical_obs=list(obs_history),
        historical_masks=list(mask_history),
        historical_actions=list(action_history),
    )

    # Build rolling window from real history
    # obs_buf / mask_buf / act_buf hold the last STATE_WINDOW_SIZE entries
    obs_buf    = list(obs_history)[-STATE_WINDOW_SIZE:]
    mask_buf   = list(mask_history)[-STATE_WINDOW_SIZE:]
    # For the action window: the action at step t is what was given at t,
    # but we override the last step's action with the target scenario action
    act_buf    = list(action_history)[-STATE_WINDOW_SIZE:]

    # Pad if fewer than STATE_WINDOW_SIZE real observations
    while len(obs_buf) < STATE_WINDOW_SIZE:
        obs_buf.insert(0,  np.zeros(DYN_DIM,  dtype=np.float32))
        mask_buf.insert(0, np.zeros(MASK_DIM, dtype=np.float32))
        act_buf.insert(0,  np.zeros(ACT_DIM,  dtype=np.float32))

    # Override the action at the most recent real step
    act_buf[-1] = action_vec.copy()

    # Build a separate buffer for the outcome window (longer)
    outcome_obs_buf    = list(obs_history)[-OUTCOME_WINDOW_SIZE:]
    outcome_mask_buf   = list(mask_history)[-OUTCOME_WINDOW_SIZE:]
    outcome_act_buf    = list(action_history)[-OUTCOME_WINDOW_SIZE:]

    for step in range(1, horizon_steps + 1):
        obs_window  = np.array(obs_buf[-STATE_WINDOW_SIZE:],  dtype=np.float32)
        mask_window = np.array(mask_buf[-STATE_WINDOW_SIZE:], dtype=np.float32)
        act_window  = np.array(act_buf[-STATE_WINDOW_SIZE:],  dtype=np.float32)

        try:
            next_obs, vent_prob = predict_next_state(
                bundle=bundle,
                obs_window=obs_window,
                mask_window=mask_window,
                static_vec=static_vec,
                action_window=act_window,
                deterministic=deterministic,
            )
        except Exception as exc:
            logger.error(f"State model failed at step {step}: {exc}", exc_info=True)
            break

        # Predicted observations have a full mask (model fully observes its prediction)
        pred_mask = np.ones(MASK_DIM, dtype=np.float32)

        sim_step = SimulatedStep(
            step_index=step,
            hours_ahead=float(step * STEP_HOURS),
            obs_normalized=next_obs,
            mask=pred_mask,
            ventilation_probability=vent_prob,
        )
        result.simulated_steps.append(sim_step)

        # Advance the rolling window for next step
        obs_buf.append(next_obs)
        mask_buf.append(pred_mask)
        act_buf.append(action_vec.copy())   # keep same intervention

        # Also accumulate for outcome window
        outcome_obs_buf.append(next_obs)
        outcome_mask_buf.append(pred_mask)
        outcome_act_buf.append(action_vec.copy())

    # --- Outcome model on the extended window ---
    try:
        out_obs    = _pad_to_window(outcome_obs_buf,  OUTCOME_WINDOW_SIZE, DYN_DIM)
        out_mask   = _pad_to_window(outcome_mask_buf, OUTCOME_WINDOW_SIZE, MASK_DIM)
        out_act    = _pad_to_window(outcome_act_buf,  OUTCOME_WINDOW_SIZE, ACT_DIM)

        outcome, death_prob = predict_outcome(
            bundle=bundle,
            obs_window=out_obs,
            mask_window=out_mask,
            static_vec=static_vec,
            action_window=out_act,
        )
        result.predicted_outcome = outcome
        result.death_probability = death_prob
    except Exception as exc:
        logger.error(f"Outcome model failed: {exc}", exc_info=True)

    return result


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _pad_to_window(buf: list, window_size: int, feature_dim: int) -> np.ndarray:
    """Take the last window_size entries from buf; zero-pad at front if shorter."""
    tail = buf[-window_size:]
    pad  = window_size - len(tail)
    if pad > 0:
        padding = [np.zeros(feature_dim, dtype=np.float32)] * pad
        tail = padding + list(tail)
    return np.array(tail, dtype=np.float32)
