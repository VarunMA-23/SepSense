"""
World Model Pydantic Schemas

All public input/output contracts for the World Model subsystem.
Used by the FastAPI routes and the service layer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------------------
# Enumerations / constants
# ---------------------------------------------------------------------------

RiskLevel = Literal["LOW", "MODERATE", "HIGH", "CRITICAL"]
ObservationType = Literal["historical", "current", "predicted"]


# ---------------------------------------------------------------------------
# Input schemas
# ---------------------------------------------------------------------------


class ClinicalObservation(BaseModel):
    """
    One time-step of clinical measurements from SepSense.

    Only the features that SepSense can supply need to be populated;
    the rest are left as None and will be treated as missing by the
    feature adapter.  Do NOT set missing values to 0 or any clinical
    normal value — that would corrupt the observation mask.
    """

    # Timestamp (simulation clock time, not real wall-clock time)
    timestamp: datetime

    # Vitals
    heart_rate:  Optional[float] = None   # bpm
    sbp:         Optional[float] = None   # mmHg  → sysbp
    dbp:         Optional[float] = None   # mmHg  → diabp
    map:         Optional[float] = None   # mmHg  → meanbp
    resp_rate:   Optional[float] = None   # breaths/min
    spo2:        Optional[float] = None   # %
    temperature: Optional[float] = None   # °C

    # GCS (single composite score or sub-scores; adapter handles both)
    gcs_total:   Optional[float] = None   # 3-15 composite
    gcs_eye:     Optional[float] = None   # 1-4
    gcs_verbal:  Optional[float] = None   # 1-5
    gcs_motor:   Optional[float] = None   # 1-6

    # Labs
    paco2:       Optional[float] = None   # mmHg
    bilirubin:   Optional[float] = None   # mg/dL
    creatinine:  Optional[float] = None   # mg/dL
    platelets:   Optional[float] = None   # K/μL
    lactate:     Optional[float] = None   # mmol/L


class StaticFeatures(BaseModel):
    """
    Patient static (admission-level) features.
    """

    age: Optional[float] = None
    gender: Optional[str] = None           # "M" / "F" / "Male" / "Female"
    charlson_comorbidity_index: Optional[float] = None


class InterventionScenario(BaseModel):
    """
    One hypothetical intervention scenario.

    vasopressor_level and iv_fluid_level must be integers 0-4:
      0 = None, 1 = Low, 2 = Medium, 3 = High, 4 = Very High.

    These map to the pretrained model's 5×5 action grid.
    """

    name: str
    vasopressor_level: int = Field(ge=0, le=4)
    iv_fluid_level:    int = Field(ge=0, le=4)
    description: Optional[str] = None

    @field_validator("name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Scenario name must not be empty")
        return v


class TrajectoryRequest(BaseModel):
    """
    Request to generate a single-scenario future trajectory.
    """

    patient_id: str
    static_features: StaticFeatures
    observation_history: List[ClinicalObservation] = Field(
        min_length=1,
        description="Chronological list of observations (oldest first)"
    )
    scenario: InterventionScenario = Field(
        default_factory=lambda: InterventionScenario(
            name="baseline", vasopressor_level=0, iv_fluid_level=0
        )
    )
    horizon_steps: int = Field(default=6, ge=1, le=12)


class SimulationRequest(BaseModel):
    """
    Request to run multiple counterfactual scenarios in one call.
    """

    patient_id: str
    static_features: StaticFeatures
    observation_history: List[ClinicalObservation] = Field(
        default_factory=list,
        description="Optional; if empty the service uses ingested live observations for this patient.",
    )
    scenarios: List[InterventionScenario] = Field(
        default_factory=lambda: [
            InterventionScenario(name="baseline", vasopressor_level=0, iv_fluid_level=0),
            InterventionScenario(name="fluids_only", vasopressor_level=0, iv_fluid_level=2,
                                 description="Hypothetical IV fluid intervention"),
            InterventionScenario(name="vasopressors_only", vasopressor_level=2, iv_fluid_level=0,
                                 description="Hypothetical vasopressor intervention"),
            InterventionScenario(name="combined", vasopressor_level=2, iv_fluid_level=2,
                                 description="Hypothetical combined intervention"),
        ]
    )
    horizon_steps: int = Field(default=6, ge=1, le=12)


# ---------------------------------------------------------------------------
# Output schemas
# ---------------------------------------------------------------------------


class PredictedStep(BaseModel):
    """
    One predicted future time-step.

    All clinical values are model predictions, NOT observed patient data.
    """

    step_index: int                   # 1-based, relative to current observation
    observation_type: ObservationType = "predicted"
    hours_ahead: float                # step_index * 4

    # Predicted measurements (denormalized to clinical units)
    heart_rate:      Optional[float] = None
    meanbp:          Optional[float] = None
    sysbp:           Optional[float] = None
    resp_rate:       Optional[float] = None
    spo2:            Optional[float] = None
    lactate:         Optional[float] = None
    creatinine:      Optional[float] = None
    platelet:        Optional[float] = None
    bilirubin_total: Optional[float] = None
    pao2:            Optional[float] = None
    temp_c:          Optional[float] = None
    output_4hourly:  Optional[float] = None

    # Derived / secondary outputs
    ventilation_probability: Optional[float] = None

    # Annotation
    is_deterioration_signal: bool = False


class DeteriorationSignal(BaseModel):
    """
    A single predicted deterioration indicator.
    """

    variable: str
    current_value: Optional[float]
    predicted_value: Optional[float]
    threshold: float
    direction: Literal["above", "below"]
    severity: RiskLevel
    step_index: int
    hours_ahead: float
    consecutive_steps: int


class InputQualityReport(BaseModel):
    """
    Assessment of the clinical input data quality.
    """

    available_features: List[str]
    missing_features: List[str]
    missing_fraction: float
    observation_count: int
    oldest_observation_hours_ago: Optional[float]
    most_recent_observation_hours_ago: Optional[float]
    warnings: List[str] = []
    inference_viable: bool


class TrajectoryResult(BaseModel):
    """
    Result of a single-scenario trajectory prediction.
    """

    simulation_id: str = Field(default_factory=lambda: str(uuid4()))
    patient_id: str
    scenario: InterventionScenario
    horizon_steps: int
    generated_at: datetime = Field(default_factory=datetime.utcnow)

    # Historical observations (from the input)
    historical_observations: List[Dict[str, Any]] = []

    # Predicted future steps
    predicted_steps: List[PredictedStep] = []

    # Outcome model output
    predicted_outcome: Optional[Literal["release", "death"]] = None
    predicted_mortality_probability: Optional[float] = None

    # Deterioration analysis
    deterioration_signals: List[DeteriorationSignal] = []
    overall_deterioration_risk: RiskLevel = "LOW"

    # Input quality
    input_quality: Optional[InputQualityReport] = None

    # Metadata
    model_version: str = "SepsisAgent-v1"
    is_simulated: bool = True  # Always True — never mix with observed data


class ScenarioComparison(BaseModel):
    """
    Comparison of one scenario against the baseline.
    """

    scenario_name: str
    baseline_name: str = "baseline"

    # Delta in key variables at the final predicted step
    delta_meanbp:    Optional[float] = None
    delta_heart_rate: Optional[float] = None
    delta_lactate:   Optional[float] = None
    delta_mortality_prob: Optional[float] = None

    # Overall trajectory direction vs baseline
    relative_improvement: Optional[Literal["better", "worse", "similar"]] = None
    summary: str = ""


class SimulationResult(BaseModel):
    """
    Result of a multi-scenario counterfactual simulation.
    """

    simulation_id: str = Field(default_factory=lambda: str(uuid4()))
    patient_id: str
    generated_at: datetime = Field(default_factory=datetime.utcnow)
    horizon_steps: int

    trajectories: List[TrajectoryResult] = []
    comparisons:  List[ScenarioComparison] = []

    # Overall input quality (shared across all scenarios)
    input_quality: Optional[InputQualityReport] = None

    model_version: str = "SepsisAgent-v1"
    is_simulated: bool = True

    # Safety warnings propagated to the frontend
    safety_warnings: List[str] = []


class WorldModelStatus(BaseModel):
    """
    Status of the World Model subsystem for a given patient.
    """

    patient_id: str
    model_available: bool
    state_checkpoint_exists: bool
    observation_count: int
    last_observation_at: Optional[datetime] = None
    missing_fraction: Optional[float] = None
    data_class: Optional[str] = None
    input_quality: Optional[InputQualityReport] = None
    last_simulation_id: Optional[str] = None
    last_prediction_at: Optional[datetime] = None
    warnings: List[str] = []
