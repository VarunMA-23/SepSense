"""
SepSense Clinical World Model

Integrates the SepsisAgent pretrained GRU-based Clinical World Model into SepSense.
Provides multi-step trajectory prediction and counterfactual scenario simulation.

Architecture:
    config.py           – All constants, feature lists, model hyperparameters
    schemas.py          – Pydantic input/output schemas
    feature_adapter.py  – Maps SepSense clinical data → World Model input tensors
    patient_state.py    – Per-patient observation history for the World Model
    model_loader.py     – Singleton model loader (loads once, reused)
    transition_model.py – Single-step state-transition inference
    outcome_model.py    – 90-day mortality prediction
    simulator.py        – Multi-step trajectory simulation
    trajectory_engine.py – Trajectory orchestration across scenarios
    counterfactual_engine.py – Scenario proposal and comparison
    uncertainty.py      – Input-quality and uncertainty assessment
    safety.py           – Hard safety guards
    service.py          – High-level service facade used by backend routes
"""

from .service import WorldModelService
from .schemas import (
    WorldModelStatus,
    TrajectoryRequest,
    TrajectoryResult,
    SimulationRequest,
    SimulationResult,
    ScenarioComparison,
)

__all__ = [
    "WorldModelService",
    "WorldModelStatus",
    "TrajectoryRequest",
    "TrajectoryResult",
    "SimulationRequest",
    "SimulationResult",
    "ScenarioComparison",
]
