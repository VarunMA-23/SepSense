"""
World Model Configuration

All constants are taken directly from the SepsisAgent reference implementation
(worldmodel_inference.py and episode_feature_config.json).  Do not change
feature ordering or model hyperparameters — these must match the checkpoint.
"""

import os
from pathlib import Path


def _load_repo_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / ".env.local")
    load_dotenv(root / ".env")


def _resolve_worldmodel_dir() -> str:
    _load_repo_dotenv()
    root = Path(__file__).resolve().parents[2]
    default = root / "SepsisAgent-main" / "worldmodel"
    raw = os.environ.get("SEPSENSE_WORLDMODEL_DIR")
    if not raw:
        return str(default)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = root / path
    return str(path)


# ---------------------------------------------------------------------------
# Checkpoint locations
# ---------------------------------------------------------------------------

# Default: resolve relative to this file so the backend can be run from any cwd.
_REPO_ROOT = Path(__file__).resolve().parents[2]  # …/Sepsense

WORLDMODEL_DIR_DEFAULT = str(_REPO_ROOT / "SepsisAgent-main" / "worldmodel")
WORLDMODEL_DIR = _resolve_worldmodel_dir()

STATE_MODEL_FILENAME   = "state_model_log.pt"
OUTCOME_MODEL_FILENAME = "outcome.pt"
SCALER_PARAMS_FILENAME = "scaler_params_log.json"
FEATURE_CONFIG_FILENAME = "episode_feature_config.json"

# ---------------------------------------------------------------------------
# Model hyperparameters  — must match training
# ---------------------------------------------------------------------------

HIDDEN_DIM        = 128
GRU_LAYERS        = 2
DROPOUT           = 0.2
STATIC_EMBED_DIM  = 32
ACTION_EMBED_DIM  = 32

# ---------------------------------------------------------------------------
# Inference window sizes  — must match training
# ---------------------------------------------------------------------------

STATE_WINDOW_SIZE   = 6   # steps fed to state model  (1 step = 4 h)
OUTCOME_WINDOW_SIZE = 12  # steps fed to outcome model (48 h)

STEP_HOURS = 4  # one model step = 4 real hours

# ---------------------------------------------------------------------------
# Feature definitions (order is canonical — must not change)
# ---------------------------------------------------------------------------

VITAL_COLS = [
    "heart_rate", "sysbp", "diabp", "meanbp",
    "resp_rate", "spo2", "temp_c", "fio2",
    "gcs_eye", "gcs_verbal", "gcs_motor",
]

LAB_COLS = [
    "albumin", "alt", "ast", "base_excess", "bicarbonate",
    "bilirubin_total", "bun", "calcium_free", "calcium_total",
    "chloride", "creatinine", "glucose", "hemoglobin", "hematocrit",
    "inr", "lactate", "magnesium", "paco2", "pao2", "ph",
    "platelet", "potassium", "pt", "ptt", "sodium", "total_co2", "wbc",
]

URINE_COLS = ["output_4hourly"]
URINE_IDX  = 38  # index of output_4hourly in DYNAMIC_COLS

DYNAMIC_COLS = VITAL_COLS + LAB_COLS + URINE_COLS   # 39 features
MASK_COLS    = VITAL_COLS + LAB_COLS                 # 38 features (urine has no mask)
STATIC_COLS  = ["age", "gender", "charlson_comorbidity_index"]  # 3 features
ACT_ONEHOT_COLS = [f"act_{i}" for i in range(10)]   # 10 features

DYN_DIM    = len(DYNAMIC_COLS)   # 39
MASK_DIM   = len(MASK_COLS)      # 38
STATIC_DIM = len(STATIC_COLS)    # 3
ACT_DIM    = len(ACT_ONEHOT_COLS)  # 10

# ---------------------------------------------------------------------------
# Action space
# The pretrained model encodes action as 10-way one-hot from a 5×5
# (vasopressor × iv_fluid) grid discretised as follows:
#
#   combined_action_id = vasopressor_level * 2 + floor(iv_fluid_level / 2)
#   (this produces indices 0-9)
#
# Supported vasopressor and fluid levels (0 = none, 4 = very high):
# ---------------------------------------------------------------------------

VASO_LEVELS  = ["None", "Low", "Medium", "High", "Very High"]
FLUID_LEVELS = ["None", "Low", "Medium", "High", "Very High"]

# Named intervention scenarios available to the counterfactual engine
SCENARIO_DEFINITIONS = {
    "baseline":    (0, 0),   # (vasopressor_level, iv_fluid_level)
    "fluids_only": (0, 2),
    "vasopressors_only": (2, 0),
    "combined":    (2, 2),
    "low_vaso":    (1, 1),
    "high_support": (3, 3),
}

# ---------------------------------------------------------------------------
# SepSense → World Model feature name mapping
# Keys = SepSense feature names; values = World Model DYNAMIC_COLS names
# Only features that have a direct, unit-compatible mapping are included.
# ---------------------------------------------------------------------------

SEPSENSE_TO_WM_VITALS = {
    "heart_rate":  "heart_rate",   # bpm
    "sbp":         "sysbp",        # mmHg
    "dbp":         "diabp",        # mmHg
    "map":         "meanbp",       # mmHg
    "resp_rate":   "resp_rate",    # breaths/min
    "spo2":        "spo2",         # %
    "temperature": "temp_c",       # °C  (SepSense stores °C already from MIMIC-IV)
    # fio2: not available in SepSense streaming — will be marked missing
    # gcs: SepSense stores a single composite GCS; WM needs 3 sub-scores
    # We propagate the total GCS across all three sub-scores as a best-effort
    # and explicitly document this in the data-quality warning.
}

SEPSENSE_TO_WM_LABS = {
    "paco2":      "paco2",
    "bilirubin":  "bilirubin_total",
    "creatinine": "creatinine",
    "platelets":  "platelet",       # K/μL
    "lactate":    "lactate",        # mmol/L
}

# ---------------------------------------------------------------------------
# Deterioration thresholds (clinical literature / SOFA criteria)
# Used for trajectory interpretation, NOT for diagnosis.
# ---------------------------------------------------------------------------

DETERIORATION_THRESHOLDS = {
    "meanbp":          {"warning": 70.0, "critical": 65.0, "direction": "below"},
    "lactate":         {"warning": 2.0,  "critical": 4.0,  "direction": "above"},
    "creatinine":      {"warning": 2.0,  "critical": 3.5,  "direction": "above"},
    "platelet":        {"warning": 100.0,"critical": 50.0, "direction": "below"},
    "bilirubin_total": {"warning": 2.0,  "critical": 6.0,  "direction": "above"},
    "heart_rate":      {"warning": 100.0,"critical": 120.0,"direction": "above"},
    "resp_rate":       {"warning": 25.0, "critical": 30.0, "direction": "above"},
    "spo2":            {"warning": 93.0, "critical": 90.0, "direction": "below"},
}

# Minimum consecutive deteriorating steps before raising a signal
DETERIORATION_CONSECUTIVE_STEPS = 2

# ---------------------------------------------------------------------------
# Input-quality thresholds
# ---------------------------------------------------------------------------

MAX_MISSING_FRACTION_FOR_INFERENCE = 0.80  # allow up to 80 % missing (model was trained with heavy missingness)
STALE_OBSERVATION_HOURS = 8.0              # warn if most recent observation > 8 h old

# ---------------------------------------------------------------------------
# Simulation limits
# ---------------------------------------------------------------------------

MAX_HORIZON_STEPS  = 12   # maximum prediction horizon (48 h)
DEFAULT_HORIZON    = 6    # default horizon (24 h)
MAX_SIMULATIONS_CACHED = 50
