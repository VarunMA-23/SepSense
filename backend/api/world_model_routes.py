"""
World Model API Routes

Endpoints:
    GET  /api/patients/{patient_id}/world-model/status
    POST /api/patients/{patient_id}/world-model/predict
    POST /api/patients/{patient_id}/world-model/simulate
    GET  /api/patients/{patient_id}/world-model/simulations/{simulation_id}
    GET  /api/patients/{patient_id}/world-model/trajectory
    GET  /api/patients/{patient_id}/world-model/simulations/{simulation_id}/compare

All endpoints validate that the World Model is available before processing.
Errors from model inference are caught and returned as structured HTTP errors;
they never crash the main monitoring pipeline.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from ml.world_model.encoder_config import encoder_simulator_active

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from ml.world_model.safety import SafetyViolation
from ml.world_model.schemas import (
    SimulationRequest,
    SimulationResult,
    TrajectoryRequest,
    TrajectoryResult,
    WorldModelStatus,
    ScenarioComparison,
)
from ml.world_model.service import WorldModelService
from ml.world_model.encoder_simulator import EncoderSimulatorService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/patients", tags=["World Model"])

# The service instance is injected via dependency; the app sets it at startup.
_service_instance: Optional[WorldModelService] = None
_encoder_sim_instance: Optional[EncoderSimulatorService] = None


def set_service(service: WorldModelService) -> None:
    """Called once at application startup to register the service."""
    global _service_instance
    _service_instance = service


def set_encoder_simulator(service: Optional[EncoderSimulatorService]) -> None:
    """Called once at application startup to register the Encoder Simulator service."""
    global _encoder_sim_instance
    _encoder_sim_instance = service


_ENCODER_DISABLED_MSG = (
    "Encoder Simulator is disabled (SEPSENSE_ENCODER_SIMULATOR_ENABLED=false). "
    "Use the World Model tab (GRU)."
)


def get_service() -> WorldModelService:
    if _service_instance is None:
        raise HTTPException(
            status_code=503,
            detail="World Model service not initialized."
        )
    return _service_instance


def get_encoder_simulator() -> EncoderSimulatorService:
    if not encoder_simulator_active():
        raise HTTPException(status_code=503, detail=_ENCODER_DISABLED_MSG)
    if _encoder_sim_instance is None:
        raise HTTPException(
            status_code=503,
            detail="Encoder Simulator service not initialized.",
        )
    return _encoder_sim_instance


async def get_encoder_simulator_ready() -> EncoderSimulatorService:
    service = get_encoder_simulator()
    await service.ensure_initialized()
    return service


# ---------------------------------------------------------------------------
# Status endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/world-model/status",
    response_model=WorldModelStatus,
    summary="World Model availability and patient-state readiness",
)
async def world_model_status(
    patient_id: str = Path(..., description="Patient subject_id"),
    service: WorldModelService = Depends(get_service),
) -> WorldModelStatus:
    """
    Returns model availability, patient-state readiness, and input-quality
    information for the given patient.
    """
    return service.get_status(patient_id)


# ---------------------------------------------------------------------------
# Single-scenario trajectory
# ---------------------------------------------------------------------------


@router.post(
    "/{patient_id}/world-model/predict",
    response_model=TrajectoryResult,
    summary="Generate a future clinical trajectory for one scenario",
)
async def predict_trajectory(
    patient_id: str = Path(...),
    request:    TrajectoryRequest = ...,
    service:    WorldModelService = Depends(get_service),
) -> TrajectoryResult:
    """
    Runs the World Model forward for the specified horizon and returns
    predicted clinical values.

    All returned values are **simulated predictions**, not patient observations.
    """
    if patient_id != request.patient_id:
        raise HTTPException(
            status_code=422,
            detail=f"Path patient_id='{patient_id}' does not match "
                   f"request.patient_id='{request.patient_id}'."
        )

    if not service.is_available:
        raise HTTPException(
            status_code=503,
            detail="World Model not available. Check /api/patients/{id}/world-model/status."
        )

    try:
        return await service.predict_trajectory(request)
    except SafetyViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error(f"Trajectory prediction failed: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Inference error: {exc}")


# ---------------------------------------------------------------------------
# Multi-scenario counterfactual simulation
# ---------------------------------------------------------------------------


@router.post(
    "/{patient_id}/world-model/simulate",
    response_model=SimulationResult,
    summary="Run counterfactual scenario simulation",
)
async def run_simulation(
    patient_id: str = Path(...),
    request:    SimulationRequest = ...,
    service:    WorldModelService = Depends(get_service),
) -> SimulationResult:
    """
    Runs multiple hypothetical intervention scenarios through the World Model
    and returns trajectories with comparative analysis.

    All outputs are **simulation results**, not clinical recommendations.
    """
    if patient_id != request.patient_id:
        raise HTTPException(
            status_code=422,
            detail=f"Path patient_id='{patient_id}' does not match "
                   f"request.patient_id='{request.patient_id}'."
        )

    if not service.is_available:
        raise HTTPException(
            status_code=503,
            detail="World Model not available."
        )

    try:
        return await service.run_simulation(request)
    except SafetyViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error(f"Simulation failed: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Simulation error: {exc}")


# ---------------------------------------------------------------------------
# Retrieve cached simulation
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/world-model/simulations/{simulation_id}",
    response_model=SimulationResult,
    summary="Retrieve a previously generated simulation",
)
async def get_simulation(
    patient_id:    str = Path(...),
    simulation_id: str = Path(...),
    service:       WorldModelService = Depends(get_service),
) -> SimulationResult:
    result = service.get_simulation(simulation_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Simulation '{simulation_id}' not found. "
                   "Simulations are cached in memory and lost on restart."
        )
    if result.patient_id != patient_id:
        raise HTTPException(
            status_code=403,
            detail="Simulation does not belong to this patient."
        )
    return result


# ---------------------------------------------------------------------------
# Trajectory history
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/world-model/trajectory",
    response_model=List[SimulationResult],
    summary="Retrieve all simulations for a patient",
)
async def get_patient_trajectory_history(
    patient_id: str = Path(...),
    service:    WorldModelService = Depends(get_service),
) -> List[SimulationResult]:
    return service.get_patient_simulations(patient_id)


# ---------------------------------------------------------------------------
# Scenario comparison
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/world-model/simulations/{simulation_id}/compare",
    response_model=List[ScenarioComparison],
    summary="Retrieve the scenario comparison for a simulation",
)
async def compare_scenarios(
    patient_id:    str = Path(...),
    simulation_id: str = Path(...),
    service:       WorldModelService = Depends(get_service),
) -> List[ScenarioComparison]:
    result = service.get_simulation(simulation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Simulation not found.")
    if result.patient_id != patient_id:
        raise HTTPException(status_code=403, detail="Forbidden.")
    return result.comparisons


# ---------------------------------------------------------------------------
# Encoder Simulator (SepDreamer AFI + RSSM) endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/{patient_id}/encoder-simulator/status",
    response_model=WorldModelStatus,
    summary="Encoder Simulator (SepDreamer AFI+RSSM) availability and readiness",
)
async def encoder_simulator_status(
    patient_id: str = Path(..., description="Patient subject_id"),
    service: EncoderSimulatorService = Depends(get_encoder_simulator),
) -> WorldModelStatus:
    return service.get_status(patient_id)


@router.post(
    "/{patient_id}/encoder-simulator/predict",
    response_model=TrajectoryResult,
    summary="Generate a future trajectory using Encoder Simulator (SepDreamer)",
)
async def encoder_simulator_predict(
    patient_id: str = Path(...),
    request: TrajectoryRequest = ...,
    service: EncoderSimulatorService = Depends(get_encoder_simulator_ready),
) -> TrajectoryResult:
    if patient_id != request.patient_id:
        raise HTTPException(
            status_code=422,
            detail=f"Path patient_id='{patient_id}' does not match request.patient_id='{request.patient_id}'.",
        )
    if not service.is_available:
        raise HTTPException(status_code=503, detail="Encoder Simulator not available.")
    try:
        return await service.predict_trajectory(request)
    except SafetyViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Encoder Simulator predict failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Inference error: {exc}")


@router.post(
    "/{patient_id}/encoder-simulator/simulate",
    response_model=SimulationResult,
    summary="Run counterfactual scenario simulation using Encoder Simulator (SepDreamer)",
)
async def encoder_simulator_simulate(
    patient_id: str = Path(...),
    request: SimulationRequest = ...,
    service: EncoderSimulatorService = Depends(get_encoder_simulator_ready),
) -> SimulationResult:
    if patient_id != request.patient_id:
        raise HTTPException(
            status_code=422,
            detail=f"Path patient_id='{patient_id}' does not match request.patient_id='{request.patient_id}'.",
        )
    if not service.is_available:
        raise HTTPException(status_code=503, detail="Encoder Simulator not available.")
    try:
        return await service.run_simulation(request)
    except SafetyViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Encoder Simulator simulation failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Simulation error: {exc}")


@router.get(
    "/{patient_id}/encoder-simulator/simulations/{simulation_id}",
    response_model=SimulationResult,
    summary="Retrieve a cached Encoder Simulator run",
)
async def get_encoder_simulation(
    patient_id: str = Path(...),
    simulation_id: str = Path(...),
    service: EncoderSimulatorService = Depends(get_encoder_simulator_ready),
) -> SimulationResult:
    result = service.get_simulation(simulation_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Simulation '{simulation_id}' not found.")
    if result.patient_id != patient_id:
        raise HTTPException(status_code=403, detail="Forbidden.")
    return result
