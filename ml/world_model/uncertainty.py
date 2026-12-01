"""
Uncertainty and Input Quality Assessment

Evaluates the quality of clinical input data before running the World Model.
Returns an InputQualityReport that is surfaced to clinicians.

No model confidence intervals are fabricated here.  Uncertainty is expressed
purely in terms of data completeness and staleness.
"""

from __future__ import annotations

from datetime import datetime
from typing import List

from .config import (
    DYNAMIC_COLS,
    MASK_COLS,
    MAX_MISSING_FRACTION_FOR_INFERENCE,
    STALE_OBSERVATION_HOURS,
)
from .feature_adapter import FeatureAdapter
from .patient_state import WorldModelPatientState
from .schemas import ClinicalObservation, InputQualityReport


def assess_input_quality(
    patient_state: WorldModelPatientState,
    adapter:       FeatureAdapter,
) -> InputQualityReport:
    """
    Assess the quality of a patient's World Model input.

    Parameters
    ----------
    patient_state : WorldModelPatientState
    adapter : FeatureAdapter

    Returns
    -------
    InputQualityReport
    """
    warnings: List[str] = []
    now = datetime.utcnow()

    if patient_state.observation_count == 0:
        return InputQualityReport(
            available_features=[],
            missing_features=DYNAMIC_COLS,
            missing_fraction=1.0,
            observation_count=0,
            oldest_observation_hours_ago=None,
            most_recent_observation_hours_ago=None,
            warnings=["No observations available for this patient."],
            inference_viable=False,
        )

    # --- Collect observed features from most recent observation ---
    latest_record = list(patient_state.history)[-1]
    mask = latest_record.mask_vec

    observed  = [col for i, col in enumerate(MASK_COLS) if mask[i] > 0.5]
    missing   = [col for i, col in enumerate(MASK_COLS) if mask[i] < 0.5]
    # output_4hourly is never observed (not in mask)
    missing.append("output_4hourly")

    missing_fraction = len(missing) / len(DYNAMIC_COLS)

    # --- Staleness ---
    latest_ts = patient_state.latest_timestamp
    oldest_ts = patient_state.oldest_timestamp

    latest_hours_ago = None
    oldest_hours_ago = None
    if latest_ts:
        latest_hours_ago = (now - latest_ts).total_seconds() / 3600
    if oldest_ts:
        oldest_hours_ago = (now - oldest_ts).total_seconds() / 3600

    if latest_hours_ago is not None and latest_hours_ago > STALE_OBSERVATION_HOURS:
        warnings.append(
            f"Most recent observation is {latest_hours_ago:.1f} hours old. "
            f"Predictions may not reflect current patient status."
        )

    if missing_fraction > 0.6:
        warnings.append(
            f"{missing_fraction:.0%} of World Model features are missing "
            f"({len(missing)}/{len(DYNAMIC_COLS)}).  "
            "Many features will be imputed from the training distribution."
        )

    # GCS sub-score note
    gcs_features = ["gcs_eye", "gcs_verbal", "gcs_motor"]
    if any(f in missing for f in gcs_features):
        warnings.append(
            "GCS sub-scores (eye, verbal, motor) were estimated from composite GCS. "
            "Provide individual sub-scores for more accurate predictions."
        )

    if "fio2" in missing:
        warnings.append(
            "FiO2 is not available from SepSense. "
            "Respiratory sub-scores may be less accurate."
        )

    # Inference viability
    inference_viable = missing_fraction <= MAX_MISSING_FRACTION_FOR_INFERENCE

    if not inference_viable:
        warnings.append(
            f"Missing fraction ({missing_fraction:.0%}) exceeds the maximum "
            f"allowed ({MAX_MISSING_FRACTION_FOR_INFERENCE:.0%}). "
            "Inference is not viable."
        )

    return InputQualityReport(
        available_features=observed,
        missing_features=missing,
        missing_fraction=round(missing_fraction, 3),
        observation_count=patient_state.observation_count,
        oldest_observation_hours_ago=oldest_hours_ago,
        most_recent_observation_hours_ago=latest_hours_ago,
        warnings=warnings,
        inference_viable=inference_viable,
    )
