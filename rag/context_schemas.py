"""
Pydantic schemas for the Patient Context Engine, Clinical Reasoning, and Copilot API.

Explicitly separates:
- Observed clinical values (vitals, labs)
- Derived clinical features (SOFA-related indicators, shock index, trends)
- Model predictions (XGBoost sepsis risk)
- Simulated / model-generated trajectories (World Model)
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

TrendDirection = Literal["increasing", "decreasing", "stable", "unknown"]
DataSourceType = Literal["SYNTHETIC", "MIMIC", "LIVE", "EXTERNAL", "UNKNOWN"]
RiskLevelType = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL", "UNKNOWN"]


class ParameterObservation(BaseModel):
    """Observed vital sign or laboratory measurement with temporal trend metadata."""

    parameter: str
    label: str
    value: Optional[float] = None
    previous_value: Optional[float] = None
    delta: Optional[float] = None
    pct_change: Optional[float] = None
    unit: Optional[str] = None
    trend: TrendDirection = "unknown"
    is_sudden_change: bool = False
    is_abnormal: bool = False
    is_persistent_abnormality: bool = False
    abnormality_reason: Optional[str] = None
    timestamp: Optional[str] = None
    freshness_seconds: Optional[float] = None
    is_outdated: bool = False
    observation_count: int = 0
    observation_type: Literal["observed"] = "observed"


class DerivedIndicator(BaseModel):
    """Derived clinical feature (explicitly distinguished from raw observations)."""

    name: str
    value: Optional[float] = None
    interpretation: str
    timestamp: Optional[str] = None
    observation_type: Literal["derived"] = "derived"


class RiskPoint(BaseModel):
    """Single XGBoost sepsis risk prediction point."""

    timestamp: str
    sepsis_probability: float
    risk_level: RiskLevelType
    sofa_score: Optional[float] = None


class RiskTrajectory(BaseModel):
    """XGBoost sepsis risk score and temporal trajectory."""

    current_probability: Optional[float] = None
    previous_probability: Optional[float] = None
    delta: Optional[float] = None
    current_risk_level: RiskLevelType = "UNKNOWN"
    previous_risk_level: RiskLevelType = "UNKNOWN"
    trend: TrendDirection = "unknown"
    current_sofa_score: Optional[float] = None
    previous_sofa_score: Optional[float] = None
    last_updated: Optional[str] = None
    history: List[RiskPoint] = Field(default_factory=list)
    observation_type: Literal["model_prediction"] = "model_prediction"


class WorldModelSummary(BaseModel):
    """
    Optional SepsisAgent GRU World Model summary.

    Explicitly marked as simulated/model-generated (never mixed with live observations).
    """

    available: bool = False
    is_simulated: Literal[True] = True
    label: str = "Simulated World Model Prediction (Not Observed)"
    horizon_hours: Optional[float] = None
    predicted_risk_trajectory: List[Dict[str, Any]] = Field(default_factory=list)
    predicted_deterioration_signals: List[str] = Field(default_factory=list)
    comparison_to_observed: Optional[str] = None
    generated_at: Optional[str] = None


class ClinicalEventSummary(BaseModel):
    """Compact summary of a recent clinical event for temporal context."""

    timestamp: str
    event_type: str
    summary: str
    is_abnormal: bool = False


class ClinicalStateSnapshot(BaseModel):
    """
    Authoritative, point-in-time clinical state snapshot for a single patient.

    Never treats missing values as zero; tracks freshness, trends, and provenance.
    """

    patient_id: str
    hadm_id: Optional[str] = None
    age: Optional[int] = None
    gender: Optional[str] = None
    admission_location: Optional[str] = None
    comorbidities: Dict[str, bool] = Field(default_factory=dict)

    data_source: DataSourceType = "UNKNOWN"
    simulation_status: str = "active"
    simulation_timestamp: Optional[str] = None
    context_version: int = 0
    updated_at: str

    vitals: Dict[str, ParameterObservation] = Field(default_factory=dict)
    labs: Dict[str, ParameterObservation] = Field(default_factory=dict)
    derived_indicators: List[DerivedIndicator] = Field(default_factory=list)

    risk_trajectory: RiskTrajectory = Field(default_factory=RiskTrajectory)
    world_model: WorldModelSummary = Field(default_factory=WorldModelSummary)
    recent_events: List[ClinicalEventSummary] = Field(default_factory=list)

    missing_parameters: List[str] = Field(default_factory=list)
    outdated_parameters: List[str] = Field(default_factory=list)
    meaningful_changes_since_last: List[str] = Field(default_factory=list)


# ============================================================
# Clinical Reasoning & Structured Recommendation Schemas
# ============================================================


class SupportingObservation(BaseModel):
    """Patient observation supporting a clinical recommendation."""

    parameter: str
    value: str
    trend: str = "unknown"
    source_type: Literal["observed", "derived", "model_prediction", "simulated"] = "observed"


class GuidelineEvidence(BaseModel):
    """Verbatim guideline citation retrieved from ChromaDB."""

    document: str
    section: str = "Surviving Sepsis Campaign Guidelines"
    page: Optional[int] = None
    passage: str
    chunk_id: Optional[str] = None
    relevance_score: Optional[float] = None


class StructuredRecommendation(BaseModel):
    """Prioritized, evidence-grounded clinical consideration (not an autonomous order)."""

    priority: int = Field(..., ge=1)
    title: str
    clinical_concern: str
    supporting_observations: List[SupportingObservation] = Field(default_factory=list)
    reasoning: str
    guideline_evidence: List[GuidelineEvidence] = Field(default_factory=list)
    clinical_considerations: List[str] = Field(default_factory=list)
    alternatives: List[str] = Field(default_factory=list)
    precautions: List[str] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    evidence_strength: str


class ClinicalAssessment(BaseModel):
    """Versioned clinical assessment for a patient at a specific context version."""

    assessment_id: str
    patient_id: str
    hadm_id: Optional[str] = None
    context_version: int
    simulation_timestamp: Optional[str] = None
    assessment_timestamp: str
    clinical_status: RiskLevelType = "UNKNOWN"
    summary: str
    recommendations: List[StructuredRecommendation] = Field(default_factory=list)
    world_model_insights: Optional[str] = None
    changes_since_previous: List[str] = Field(default_factory=list)
    evidence_sufficient: bool = True
    status: Literal["ok", "insufficient_evidence", "llm_unavailable", "error"] = "ok"
    status_message: Optional[str] = None
    model_version: str = "unknown"
    generation_time_ms: int = 0
    disclaimer: str = (
        "Clinical decision-support prototype only. Recommendations are guideline-grounded "
        "considerations requiring qualified clinician judgment and are not autonomous orders."
    )


# ============================================================
# Conversational Copilot Schemas
# ============================================================


class CopilotChatMessage(BaseModel):
    """Single turn in a patient-isolated copilot conversation."""

    role: Literal["user", "assistant"]
    content: str
    timestamp: str
    context_version: Optional[int] = None
    citations: List[GuidelineEvidence] = Field(default_factory=list)


class CopilotChatRequest(BaseModel):
    """Request payload for POST /api/patients/{patient_id}/copilot/chat."""

    question: str = Field(..., min_length=1, max_length=2000)
    conversation_id: Optional[str] = None


class CopilotChatResponse(BaseModel):
    """Response payload from the patient-aware clinical copilot."""

    patient_id: str
    conversation_id: str
    context_version: int
    simulation_timestamp: Optional[str] = None
    answer: str
    citations: List[GuidelineEvidence] = Field(default_factory=list)
    suggested_questions: List[str] = Field(default_factory=list)
    evidence_sufficient: bool = True
    status: Literal["ok", "insufficient_evidence", "llm_unavailable", "error"] = "ok"
    status_message: Optional[str] = None
    disclaimer: str = (
        "Decision-support response grounded in latest observed patient context and "
        "retrieved guideline passages. Verify clinically before acting."
    )


class CopilotStatus(BaseModel):
    """Health and readiness status of the Clinical Copilot for a patient."""

    patient_id: str
    has_patient_context: bool
    context_version: int = 0
    rag_embeddings_ready: bool = False
    rag_generation_ready: bool = False
    world_model_available: bool = False
    latest_assessment_id: Optional[str] = None
    assessment_count: int = 0
    in_flight_reassessment: bool = False
