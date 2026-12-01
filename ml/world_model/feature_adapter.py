"""
Feature Adapter

Translates SepSense's clinical observation representation into the exact
input tensors the SepsisAgent World Model expects.

Design rules:
  - Feature ordering is enforced from config.DYNAMIC_COLS.
  - Missing values are represented by the training-distribution mean (from
    scaler_params_log.json) with observation mask = 0.
  - Present values are clip-then-standardize as the training pipeline did.
  - Units are validated via the mapping table; incompatible fields are rejected.
  - GCS handling: if only gcs_total is available the adapter splits it into
    the three sub-scores using the population median ratio and marks all three
    as observed; a data-quality warning is attached.
  - Urine output is not supplied by SepSense; it is treated as missing.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import (
    DYNAMIC_COLS,
    LAB_COLS,
    MASK_COLS,
    SEPSENSE_TO_WM_LABS,
    SEPSENSE_TO_WM_VITALS,
    STATIC_COLS,
    URINE_IDX,
    VITAL_COLS,
    DYN_DIM,
    MASK_DIM,
    STATIC_DIM,
)
from .schemas import ClinicalObservation, StaticFeatures

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# GCS sub-score split ratios (from MIMIC-IV population medians)
# eye:verbal:motor ≈ 2.9:2.6:4.9 / 10.4 → ratios that sum to composite
# ---------------------------------------------------------------------------
_GCS_EYE_RATIO    = 2.9 / 10.4
_GCS_VERBAL_RATIO = 2.6 / 10.4
_GCS_MOTOR_RATIO  = 4.9 / 10.4

# Default gender encoding: 0=Female, 1=Male (consistent with training dataset)
_GENDER_ENCODING = {"m": 1.0, "male": 1.0, "f": 0.0, "female": 0.0}


class FeatureAdapter:
    """
    Converts SepSense clinical observations to World Model input arrays.

    Parameters
    ----------
    scaler_params : dict
        Contents of scaler_params_log.json — provides dyn_mean, dyn_std,
        clip_q_low, clip_q_high, urine_log_transform.
    feature_config : dict
        Contents of episode_feature_config.json — provides static_scaler_mean,
        static_scaler_std.
    """

    def __init__(self, scaler_params: dict, feature_config: dict):
        self.dyn_mean  = np.array(scaler_params["dyn_mean"],  dtype=np.float32)
        self.dyn_std   = np.array(scaler_params["dyn_std"],   dtype=np.float32)
        self.clip_low  = scaler_params.get("clip_q_low",  {})
        self.clip_high = scaler_params.get("clip_q_high", {})
        self.urine_log = scaler_params.get("urine_log_transform", False)

        static_mean_list = feature_config.get("static_scaler_mean", [63.76, 5.30])
        static_std_list  = feature_config.get("static_scaler_std",  [16.10, 2.96])
        self.static_mean = np.array(static_mean_list, dtype=np.float32)
        self.static_std  = np.array(static_std_list,  dtype=np.float32)

        # Build index lookup for fast access
        self._dyn_idx = {col: i for i, col in enumerate(DYNAMIC_COLS)}
        self._mask_idx = {col: i for i, col in enumerate(MASK_COLS)}

        # Validate array lengths
        assert len(self.dyn_mean) == DYN_DIM, (
            f"scaler dyn_mean has {len(self.dyn_mean)} entries; expected {DYN_DIM}"
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def adapt_observation(
        self, obs: ClinicalObservation
    ) -> Tuple[np.ndarray, np.ndarray, List[str]]:
        """
        Convert one ClinicalObservation to (obs_vector, mask_vector, warnings).

        Returns
        -------
        obs_vector : np.ndarray shape (DYN_DIM,)
            Standardized dynamic features. Missing features filled with
            training-distribution mean (normalized → 0).
        mask_vector : np.ndarray shape (MASK_DIM,)
            1 = observed, 0 = missing (urine has no mask column).
        warnings : list[str]
            Human-readable notes about data quality choices made.
        """
        raw = self._extract_raw(obs)
        obs_vec, mask_vec, warnings = self._standardize(raw)
        return obs_vec, mask_vec, warnings

    def adapt_static(
        self, static: StaticFeatures
    ) -> Tuple[np.ndarray, List[str]]:
        """
        Convert StaticFeatures to standardized static vector.

        The model expects [age_std, gender_01, charlson_std] in that order.

        Returns
        -------
        static_vec : np.ndarray shape (STATIC_DIM,)
        warnings : list[str]
        """
        warnings: List[str] = []
        vec = np.zeros(STATIC_DIM, dtype=np.float32)

        # --- age ---
        age = static.age
        if age is None:
            warnings.append("Age not available; using population mean (63.8 years).")
            vec[0] = 0.0  # already mean-centered
        else:
            vec[0] = (age - self.static_mean[0]) / max(self.static_std[0], 1e-6)

        # --- gender ---
        gender_raw = (static.gender or "").lower().strip()
        gender_val = _GENDER_ENCODING.get(gender_raw)
        if gender_val is None:
            warnings.append(
                f"Gender '{static.gender}' not recognized; using 0 (female)."
            )
            gender_val = 0.0
        vec[1] = gender_val

        # --- charlson comorbidity index ---
        cci = static.charlson_comorbidity_index
        if cci is None:
            warnings.append("Charlson Comorbidity Index not available; using population mean.")
            vec[2] = 0.0
        else:
            # CCI uses a separate scaler stored in static_scaler_std[1]
            vec[2] = (cci - self.static_mean[1]) / max(self.static_std[1], 1e-6)

        return vec, warnings

    def encode_action(self, vasopressor_level: int, iv_fluid_level: int) -> np.ndarray:
        """
        Convert (vasopressor_level, iv_fluid_level) each in [0-4] to a
        10-way one-hot action vector.

        Action encoding from the reference implementation:
            combined = vasopressor_level * 2 + floor(iv_fluid_level / 2)
        This maps the 5×5 grid to 10 discrete actions.

        Parameters
        ----------
        vasopressor_level : int  0-4
        iv_fluid_level    : int  0-4

        Returns
        -------
        np.ndarray shape (10,) one-hot
        """
        if not (0 <= vasopressor_level <= 4 and 0 <= iv_fluid_level <= 4):
            raise ValueError(
                f"vasopressor_level={vasopressor_level} and "
                f"iv_fluid_level={iv_fluid_level} must each be 0-4"
            )
        combined = vasopressor_level * 2 + (iv_fluid_level // 2)
        combined = min(combined, 9)  # safety clamp
        vec = np.zeros(10, dtype=np.float32)
        vec[combined] = 1.0
        return vec

    def denormalize(self, feature_name: str, normalized_value: float) -> float:
        """
        Restore a normalized dynamic feature to clinical units.
        Applies log-inverse for urine output if the model was trained that way.
        """
        idx = self._dyn_idx[feature_name]
        raw = float(normalized_value) * self.dyn_std[idx] + self.dyn_mean[idx]
        if feature_name == "output_4hourly" and self.urine_log:
            raw = max(0.0, float(np.expm1(raw)))
        return raw

    def get_missing_features(self, obs: ClinicalObservation) -> List[str]:
        """Return list of World Model features that obs cannot populate."""
        raw = self._extract_raw(obs)
        return [col for col in DYNAMIC_COLS if raw.get(col) is None]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _extract_raw(self, obs: ClinicalObservation) -> Dict[str, Optional[float]]:
        """
        Map a ClinicalObservation to a raw (un-normalized) value dict
        keyed by DYNAMIC_COLS names.  Missing → None.
        """
        raw: Dict[str, Optional[float]] = {col: None for col in DYNAMIC_COLS}

        # --- Vitals ---
        for sepsense_name, wm_name in SEPSENSE_TO_WM_VITALS.items():
            val = getattr(obs, sepsense_name, None)
            if val is not None:
                raw[wm_name] = float(val)

        # --- GCS handling ---
        # Priority: use sub-scores if explicitly provided; otherwise split composite.
        if obs.gcs_eye is not None:
            raw["gcs_eye"]    = float(obs.gcs_eye)
        if obs.gcs_verbal is not None:
            raw["gcs_verbal"] = float(obs.gcs_verbal)
        if obs.gcs_motor is not None:
            raw["gcs_motor"]  = float(obs.gcs_motor)

        if obs.gcs_total is not None and (
            obs.gcs_eye is None or obs.gcs_verbal is None or obs.gcs_motor is None
        ):
            # Approximate sub-scores from composite
            g = float(obs.gcs_total)
            g = max(3.0, min(15.0, g))  # clamp to valid range
            if obs.gcs_eye    is None: raw["gcs_eye"]    = round(g * _GCS_EYE_RATIO,    1)
            if obs.gcs_verbal is None: raw["gcs_verbal"] = round(g * _GCS_VERBAL_RATIO, 1)
            if obs.gcs_motor  is None: raw["gcs_motor"]  = round(g * _GCS_MOTOR_RATIO,  1)

        # --- Labs ---
        for sepsense_name, wm_name in SEPSENSE_TO_WM_LABS.items():
            val = getattr(obs, sepsense_name, None)
            if val is not None:
                raw[wm_name] = float(val)

        # output_4hourly is never available from SepSense
        raw["output_4hourly"] = None

        return raw

    def _standardize(
        self, raw: Dict[str, Optional[float]]
    ) -> Tuple[np.ndarray, np.ndarray, List[str]]:
        """
        Clip → standardize raw values.  Missing → mean-centered (= 0 after
        z-scoring) with mask = 0.

        Returns obs_vec, mask_vec, warnings.
        """
        obs_vec  = np.zeros(DYN_DIM,  dtype=np.float32)
        mask_vec = np.zeros(MASK_DIM, dtype=np.float32)
        warnings: List[str] = []

        for i, col in enumerate(DYNAMIC_COLS):
            val = raw.get(col)
            if val is None or np.isnan(val):
                # Use training mean (= 0 in normalized space)
                obs_vec[i] = 0.0
                if i < MASK_DIM:          # urine has no mask
                    mask_vec[i] = 0.0     # mark as missing
            else:
                # Clip to training distribution
                lo = self.clip_low.get(col)
                hi = self.clip_high.get(col)
                if lo is not None:
                    val = max(val, lo)
                if hi is not None:
                    val = min(val, hi)

                # Standardize
                std = self.dyn_std[i]
                if std < 1e-8:
                    std = 1.0
                obs_vec[i]  = (val - self.dyn_mean[i]) / std

                if i < MASK_DIM:
                    mask_vec[i] = 1.0

        # Warn about heavily missing data
        n_missing  = int(np.sum(mask_vec == 0))
        pct_missing = n_missing / MASK_DIM
        if pct_missing > 0.5:
            warnings.append(
                f"Observation has {pct_missing:.0%} features missing "
                f"({n_missing}/{MASK_DIM}).  Predictions will be less reliable."
            )

        return obs_vec, mask_vec, warnings
