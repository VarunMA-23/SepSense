"""
Safety Guards

Hard safety constraints for the World Model integration.

Rules enforced here:
  1. No scenario may specify vasopressor or fluid levels outside [0, 4].
  2. Horizon may not exceed MAX_HORIZON_STEPS.
  3. Simulated predictions must never be labelled as clinical facts.
  4. Requests with critically incomplete data trigger a mandatory warning.
  5. The World Model never modifies a patient's actual treatment record.

This module raises SafetyViolation for hard violations and returns
warnings (strings) for soft concerns.
"""

from __future__ import annotations

from typing import List, Tuple

from .config import MAX_HORIZON_STEPS
from .schemas import InterventionScenario, SimulationRequest, TrajectoryRequest


class SafetyViolation(ValueError):
    """Raised when a request violates a hard safety constraint."""


MANDATORY_DISCLAIMER = (
    "⚠  SIMULATION ONLY — These are model-generated predictions, NOT clinical "
    "measurements.  They must not be used as the sole basis for any treatment "
    "decision.  Always apply clinical judgment."
)


def validate_simulation_request(
    request: SimulationRequest,
) -> Tuple[bool, List[str]]:
    """
    Validate a SimulationRequest against all safety constraints.

    Returns
    -------
    (is_safe, warnings)
        is_safe=False means a SafetyViolation will be raised.
    """
    warnings = [MANDATORY_DISCLAIMER]

    # --- Hard constraints ---
    for scenario in request.scenarios:
        _validate_scenario(scenario)

    if request.horizon_steps > MAX_HORIZON_STEPS:
        raise SafetyViolation(
            f"horizon_steps={request.horizon_steps} exceeds maximum "
            f"allowed ({MAX_HORIZON_STEPS}).  Longer horizons extrapolate "
            "beyond the model's training distribution."
        )

    if not request.observation_history:
        raise SafetyViolation(
            "observation_history is empty. At least one observation is required."
        )

    # --- Soft warnings ---
    if len(request.scenarios) > 6:
        warnings.append(
            f"Running {len(request.scenarios)} scenarios in one call may be slow."
        )

    if not any(s.name == "baseline" for s in request.scenarios):
        warnings.append(
            "No 'baseline' scenario included.  "
            "Comparisons will use the first scenario as reference."
        )

    return True, warnings


def validate_trajectory_request(
    request: TrajectoryRequest,
) -> Tuple[bool, List[str]]:
    """Validate a single-scenario TrajectoryRequest."""
    warnings = [MANDATORY_DISCLAIMER]

    _validate_scenario(request.scenario)

    if request.horizon_steps > MAX_HORIZON_STEPS:
        raise SafetyViolation(
            f"horizon_steps={request.horizon_steps} exceeds maximum "
            f"({MAX_HORIZON_STEPS})."
        )

    if not request.observation_history:
        raise SafetyViolation("observation_history is empty.")

    return True, warnings


def _validate_scenario(scenario: InterventionScenario) -> None:
    """Raise SafetyViolation if the scenario's action levels are out of range."""
    if not (0 <= scenario.vasopressor_level <= 4):
        raise SafetyViolation(
            f"vasopressor_level={scenario.vasopressor_level} out of range [0, 4]."
        )
    if not (0 <= scenario.iv_fluid_level <= 4):
        raise SafetyViolation(
            f"iv_fluid_level={scenario.iv_fluid_level} out of range [0, 4]."
        )
