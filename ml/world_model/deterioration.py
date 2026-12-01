"""
Deterioration Analysis

Interprets predicted trajectories to identify potential deterioration signals.
This layer does NOT make clinical diagnoses.  It identifies patterns in
predicted values that cross configured thresholds and returns structured signals
for display.

Signals are based on:
  - Values crossing clinical threshold (from config.DETERIORATION_THRESHOLDS)
  - Consecutive steps with worsening trend
  - Ventilation probability trend
"""

from __future__ import annotations

import logging
from typing import List, Tuple

from .config import DETERIORATION_CONSECUTIVE_STEPS, DETERIORATION_THRESHOLDS
from .feature_adapter import FeatureAdapter
from .schemas import DeteriorationSignal, PredictedStep, RiskLevel, TrajectoryResult

logger = logging.getLogger(__name__)


def analyse_trajectory(
    traj:    TrajectoryResult,
    adapter: FeatureAdapter,
) -> Tuple[List[DeteriorationSignal], RiskLevel]:
    """
    Scan a TrajectoryResult's predicted steps for deterioration signals.

    Returns
    -------
    signals : list of DeteriorationSignal
    overall_risk : RiskLevel
    """
    signals: List[DeteriorationSignal] = []

    if not traj.predicted_steps:
        return signals, "LOW"

    for feature, criteria in DETERIORATION_THRESHOLDS.items():
        direction    = criteria["direction"]
        warn_thresh  = criteria["warning"]
        crit_thresh  = criteria["critical"]

        # Map DYNAMIC_COLS name to PredictedStep field name
        field_name = _field_for_feature(feature)
        if field_name is None:
            continue

        # Collect per-step values
        step_values = [
            (step, getattr(step, field_name, None))
            for step in traj.predicted_steps
        ]

        # Find the first run of consecutive deteriorating steps
        consecutive = 0
        first_bad_step = None
        worst_step  = None
        worst_value = None

        for step, value in step_values:
            if value is None:
                consecutive = 0
                continue

            is_bad = (
                (direction == "above" and value >= warn_thresh) or
                (direction == "below" and value <= warn_thresh)
            )

            if is_bad:
                consecutive += 1
                if first_bad_step is None:
                    first_bad_step = step
                if worst_value is None:
                    worst_value = value
                    worst_step  = step
                elif direction == "above" and value > worst_value:
                    worst_value = value
                    worst_step  = step
                elif direction == "below" and value < worst_value:
                    worst_value = value
                    worst_step  = step
            else:
                consecutive = 0
                first_bad_step = None
                worst_value = None
                worst_step  = None

            if consecutive >= DETERIORATION_CONSECUTIVE_STEPS and worst_step is not None:
                # Determine severity
                if (direction == "above" and worst_value >= crit_thresh) or \
                   (direction == "below" and worst_value <= crit_thresh):
                    severity: RiskLevel = "CRITICAL"
                else:
                    severity = "HIGH"

                # Find current (last historical) value for context
                current_val = _get_current_value(traj, field_name)

                sig = DeteriorationSignal(
                    variable=feature,
                    current_value=current_val,
                    predicted_value=round(worst_value, 3),
                    threshold=warn_thresh,
                    direction=direction,
                    severity=severity,
                    step_index=worst_step.step_index,
                    hours_ahead=worst_step.hours_ahead,
                    consecutive_steps=consecutive,
                )
                signals.append(sig)
                # Only report one signal per feature (the worst run)
                break

    # Ventilation signal
    vent_sig = _check_ventilation_trend(traj.predicted_steps)
    if vent_sig:
        signals.append(vent_sig)

    # Overall risk = worst severity among all signals
    overall = _aggregate_risk(signals)

    return signals, overall


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _field_for_feature(feature: str) -> str | None:
    """Map a DYNAMIC_COLS name to the PredictedStep field name."""
    # Most are identical; handle the ones that differ
    mapping = {
        "platelet": "platelet",
        "bilirubin_total": "bilirubin_total",
        "meanbp":     "meanbp",
        "heart_rate": "heart_rate",
        "resp_rate":  "resp_rate",
        "spo2":       "spo2",
        "lactate":    "lactate",
        "creatinine": "creatinine",
    }
    return mapping.get(feature)


def _get_current_value(traj: TrajectoryResult, field_name: str) -> float | None:
    """Get the last historical value for a field."""
    for obs in reversed(traj.historical_observations):
        # historical obs are dicts
        val = obs.get(field_name)
        if val is not None:
            return float(val)
    return None


def _check_ventilation_trend(steps: List[PredictedStep]) -> DeteriorationSignal | None:
    """Signal if ventilation probability > 0.5 for 2+ consecutive steps."""
    consecutive = 0
    first_step  = None
    for step in steps:
        p = step.ventilation_probability
        if p is not None and p > 0.5:
            consecutive += 1
            if first_step is None:
                first_step = step
        else:
            consecutive = 0
            first_step  = None
        if consecutive >= DETERIORATION_CONSECUTIVE_STEPS and first_step is not None:
            return DeteriorationSignal(
                variable="ventilation_probability",
                current_value=None,
                predicted_value=round(p, 3),
                threshold=0.5,
                direction="above",
                severity="HIGH",
                step_index=first_step.step_index,
                hours_ahead=first_step.hours_ahead,
                consecutive_steps=consecutive,
            )
    return None


def _aggregate_risk(signals: List[DeteriorationSignal]) -> RiskLevel:
    if not signals:
        return "LOW"
    order = {"LOW": 0, "MODERATE": 1, "HIGH": 2, "CRITICAL": 3}
    worst = max(signals, key=lambda s: order.get(s.severity, 0))
    return worst.severity
