"""
Counterfactual Engine

Coordinates multiple scenario trajectories for a single patient and
produces the comparative analysis.

Workflow:
  1. Accept a list of InterventionScenarios.
  2. Run one trajectory per scenario (using the same patient state each time).
  3. Identify the baseline scenario.
  4. Compute delta metrics relative to baseline.
  5. Return a SimulationResult with all trajectories and comparisons.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from .config import DYNAMIC_COLS
from .feature_adapter import FeatureAdapter
from .model_loader import WorldModelBundle
from .patient_state import WorldModelPatientState
from .schemas import (
    InterventionScenario,
    ScenarioComparison,
    SimulationResult,
    TrajectoryResult,
)
from .trajectory_engine import build_trajectory
from .deterioration import analyse_trajectory

logger = logging.getLogger(__name__)

# Key metrics used for comparative delta analysis
_COMPARE_METRICS = ["meanbp", "heart_rate", "lactate"]


def run_simulation(
    bundle:         WorldModelBundle,
    patient_state:  WorldModelPatientState,
    scenarios:      List[InterventionScenario],
    adapter:        FeatureAdapter,
    horizon_steps:  int = 6,
) -> SimulationResult:
    """
    Run all counterfactual scenarios for a patient.

    Parameters
    ----------
    bundle, patient_state, adapter : as usual
    scenarios : list of InterventionScenario
        Should include a "baseline" scenario (vasopressor=0, fluid=0).
        If none is named "baseline", the first scenario is used as reference.
    horizon_steps : int

    Returns
    -------
    SimulationResult with all trajectories, comparisons, and safety warnings.
    """
    if not scenarios:
        raise ValueError("At least one scenario is required.")

    trajectories: List[TrajectoryResult] = []
    safety_warnings: List[str] = []

    # --- Shared input quality from first build ---
    shared_quality = None

    for scenario in scenarios:
        try:
            traj = build_trajectory(
                bundle=bundle,
                patient_state=patient_state,
                scenario=scenario,
                adapter=adapter,
                horizon_steps=horizon_steps,
                deterministic=True,  # deterministic for fair comparison
            )

            # Annotate deterioration signals
            traj.deterioration_signals, traj.overall_deterioration_risk = (
                analyse_trajectory(traj, adapter)
            )

            if shared_quality is None:
                shared_quality = traj.input_quality

            trajectories.append(traj)

        except Exception as exc:
            logger.error(
                f"Trajectory failed for scenario '{scenario.name}': {exc}",
                exc_info=True,
            )
            safety_warnings.append(
                f"Scenario '{scenario.name}' could not be simulated: {exc}"
            )

    if not trajectories:
        raise RuntimeError(
            "All scenarios failed. Cannot produce simulation result. "
            "Check the warnings for details."
        )

    # --- Comparison ---
    baseline = _find_baseline(trajectories)
    comparisons = []
    for traj in trajectories:
        if traj.scenario.name == (baseline.scenario.name if baseline else ""):
            continue
        cmp = _compare(traj, baseline)
        comparisons.append(cmp)

    # --- Safety warnings ---
    if shared_quality and not shared_quality.inference_viable:
        safety_warnings.append(
            "Input data quality is poor. Predictions should be treated with "
            "extra caution. See the input quality report for details."
        )

    # Pull per-trajectory simulation ID from the first trajectory
    simulation_id = trajectories[0].simulation_id if trajectories else ""

    result = SimulationResult(
        simulation_id=simulation_id,
        patient_id=patient_state.patient_id,
        horizon_steps=horizon_steps,
        trajectories=trajectories,
        comparisons=comparisons,
        input_quality=shared_quality,
        safety_warnings=safety_warnings,
    )

    # Persist simulation ID in patient state
    patient_state.last_simulation_id = simulation_id

    return result


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _find_baseline(trajectories: List[TrajectoryResult]) -> Optional[TrajectoryResult]:
    """Find the baseline scenario (name == 'baseline', or first if absent)."""
    for t in trajectories:
        if t.scenario.name == "baseline":
            return t
    return trajectories[0] if trajectories else None


def _compare(
    traj: TrajectoryResult,
    baseline: Optional[TrajectoryResult],
) -> ScenarioComparison:
    """Compute delta metrics relative to baseline at the final predicted step."""
    if baseline is None or not traj.predicted_steps or not baseline.predicted_steps:
        return ScenarioComparison(
            scenario_name=traj.scenario.name,
            summary="Comparison not available.",
        )

    # Use the final predicted step for comparison
    traj_final = traj.predicted_steps[-1]
    base_final = baseline.predicted_steps[-1]

    delta_meanbp = _safe_delta(traj_final.meanbp, base_final.meanbp)
    delta_hr     = _safe_delta(traj_final.heart_rate, base_final.heart_rate)
    delta_lac    = _safe_delta(traj_final.lactate, base_final.lactate)
    delta_mort   = _safe_delta(
        traj.predicted_mortality_probability,
        baseline.predicted_mortality_probability,
    )

    # Classify relative improvement
    relative: str = "similar"
    score = 0
    if delta_meanbp is not None:
        score += (1 if delta_meanbp > 2 else -1 if delta_meanbp < -2 else 0)
    if delta_lac is not None:
        score += (-1 if delta_lac > 0.2 else 1 if delta_lac < -0.2 else 0)
    if delta_mort is not None:
        score += (-1 if delta_mort > 0.02 else 1 if delta_mort < -0.02 else 0)
    if score >= 2:
        relative = "better"
    elif score <= -2:
        relative = "worse"

    summary_parts = []
    if delta_meanbp is not None:
        direction = "higher" if delta_meanbp > 0 else "lower"
        summary_parts.append(f"MAP {abs(delta_meanbp):.1f} mmHg {direction}")
    if delta_lac is not None:
        direction = "higher" if delta_lac > 0 else "lower"
        summary_parts.append(f"lactate {abs(delta_lac):.2f} mmol/L {direction}")
    if delta_mort is not None:
        direction = "higher" if delta_mort > 0 else "lower"
        summary_parts.append(f"mortality prob {abs(delta_mort):.3f} {direction}")

    summary = (
        f"Compared to {baseline.scenario.name}: "
        + (", ".join(summary_parts) if summary_parts else "no significant difference")
        + " (simulation only — not a clinical recommendation)"
    )

    return ScenarioComparison(
        scenario_name=traj.scenario.name,
        baseline_name=baseline.scenario.name,
        delta_meanbp=delta_meanbp,
        delta_heart_rate=delta_hr,
        delta_lactate=delta_lac,
        delta_mortality_prob=delta_mort,
        relative_improvement=relative,
        summary=summary,
    )


def _safe_delta(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    return round(a - b, 4)
