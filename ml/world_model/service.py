"""
World Model Service

High-level facade used by the FastAPI routes.  Encapsulates:
  - Lazy model loading
  - Per-patient state management
  - Simulation cache
  - Feature adapter lifecycle
  - Async-safe execution (runs PyTorch in a thread pool)

A single WorldModelService instance is created at application startup
and reused for all requests.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import OrderedDict
from datetime import datetime
from typing import Dict, List, Optional

import json
from pathlib import Path

from .config import (
    DEFAULT_HORIZON,
    FEATURE_CONFIG_FILENAME,
    MAX_SIMULATIONS_CACHED,
    OUTCOME_MODEL_FILENAME,
    SCALER_PARAMS_FILENAME,
    STATE_MODEL_FILENAME,
    STEP_HOURS,
    WORLDMODEL_DIR,
)
from .isolated_client import IsolatedWorldModelClient, use_isolated_world_model
from .counterfactual_engine import run_simulation
from .feature_adapter import FeatureAdapter
from .model_loader import WorldModelBundle, is_model_available, load_world_model
from .patient_state import WorldModelPatientState, WorldModelStateStore
from .safety import SafetyViolation, validate_simulation_request, validate_trajectory_request
from .schemas import (
    ClinicalObservation,
    InputQualityReport,
    InterventionScenario,
    SimulationRequest,
    SimulationResult,
    StaticFeatures,
    TrajectoryRequest,
    TrajectoryResult,
    WorldModelStatus,
)
from .trajectory_engine import build_trajectory
from .uncertainty import assess_input_quality

logger = logging.getLogger(__name__)


class WorldModelService:
    """
    Singleton service that the backend API calls.

    Thread safety: PyTorch inference is dispatched to a thread-pool executor
    so it does not block the asyncio event loop.
    """

    def __init__(self, model_dir: Optional[str] = None):
        self._model_dir  = model_dir
        self._bundle:  Optional[WorldModelBundle] = None
        self._adapter: Optional[FeatureAdapter]   = None
        self._state_store = WorldModelStateStore(ttl_hours=24.0)

        # LRU simulation cache: simulation_id → SimulationResult
        self._sim_cache: OrderedDict[str, SimulationResult] = OrderedDict()

        self._init_error: Optional[str] = None
        self._isolated: Optional[IsolatedWorldModelClient] = None
        self._use_isolated = use_isolated_world_model()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """
        Load checkpoints once at application startup.

        On macOS, XGBoost (streaming ML) and in-process GRU checkpoint load
        conflict; GRU inference runs in a dedicated worker subprocess instead.
        """
        try:
            dirpath = Path(self._model_dir or WORLDMODEL_DIR)
            for fname in (
                STATE_MODEL_FILENAME,
                OUTCOME_MODEL_FILENAME,
                SCALER_PARAMS_FILENAME,
                FEATURE_CONFIG_FILENAME,
            ):
                if not (dirpath / fname).exists():
                    raise FileNotFoundError(f"Missing World Model file: {dirpath / fname}")

            with open(dirpath / SCALER_PARAMS_FILENAME) as f:
                scaler_params = json.load(f)
            with open(dirpath / FEATURE_CONFIG_FILENAME) as f:
                feature_config = json.load(f)
            self._adapter = FeatureAdapter(scaler_params, feature_config)

            if self._use_isolated:
                self._isolated = IsolatedWorldModelClient(str(dirpath))
                await self._isolated.start()
                logger.info(
                    "WorldModelService: isolated worker ready (adapter on API process)"
                )
            else:
                self._bundle = load_world_model(self._model_dir)
                logger.info("WorldModelService: in-process models loaded")
        except Exception as exc:
            self._init_error = str(exc)
            logger.error(
                f"WorldModelService: failed to load models: {exc}", exc_info=True
            )

    @property
    def is_available(self) -> bool:
        if self._adapter is None:
            return False
        return self._bundle is not None or self._isolated is not None

    # ------------------------------------------------------------------
    # Patient State Management
    # ------------------------------------------------------------------

    def push_observation(
        self,
        patient_id:      str,
        observation:     ClinicalObservation,
        static_features: Optional[StaticFeatures] = None,
        vasopressor_level: int = 0,
        iv_fluid_level:    int = 0,
        data_class:        Optional[str] = None,
    ) -> List[str]:
        """
        Accept one new clinical observation for a patient.

        Called by the ML streaming pipeline whenever a new chartevent/lab
        arrives.  Returns a list of adapter warnings.

        Parameters
        ----------
        patient_id : str
        observation : ClinicalObservation
        static_features : StaticFeatures, optional
            Provide on first call or whenever demographics change.
        vasopressor_level, iv_fluid_level : int
            Current intervention levels for this observation step.

        Returns
        -------
        list of warning strings (data quality notes)
        """
        if self._adapter is None:
            return ["World Model not available."]

        state = self._state_store.get_or_create(patient_id)

        # Update static features if provided
        if static_features is not None:
            static_vec, stat_warnings = self._adapter.adapt_static(static_features)
            state.static_vec = static_vec
        else:
            stat_warnings = []

        # Adapt observation
        obs_vec, mask_vec, obs_warnings = self._adapter.adapt_observation(observation)

        # Encode the current action
        action_vec = self._adapter.encode_action(vasopressor_level, iv_fluid_level)

        # Push to history
        if state.history and state.history[-1].timestamp == observation.timestamp:
            logger.debug(
                "Skipping duplicate World Model observation for %s at %s",
                patient_id,
                observation.timestamp,
            )
            return stat_warnings + obs_warnings

        if data_class:
            state.stream_data_class = data_class

        state.push(
            timestamp=observation.timestamp,
            obs_vec=obs_vec,
            mask_vec=mask_vec,
            action_vec=action_vec,
            raw_obs=observation,
        )

        return stat_warnings + obs_warnings

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def get_status(self, patient_id: str) -> WorldModelStatus:
        """Return World Model availability and state for a patient."""
        warnings: List[str] = []

        if not self.is_available:
            warnings.append(
                self._init_error or "World Model checkpoints not loaded."
            )
            return WorldModelStatus(
                patient_id=patient_id,
                model_available=False,
                state_checkpoint_exists=False,
                observation_count=0,
                warnings=warnings,
            )

        state = self._state_store.get(patient_id)
        obs_count  = state.observation_count if state else 0
        has_static = state is not None and state.static_vec is not None

        quality: Optional[InputQualityReport] = None
        if state and obs_count > 0:
            quality = assess_input_quality(state, self._adapter)
            if quality.warnings:
                warnings.extend(quality.warnings)

        last_obs = state.history[-1].timestamp if state and state.history else None

        return WorldModelStatus(
            patient_id=patient_id,
            model_available=True,
            state_checkpoint_exists=state is not None,
            observation_count=obs_count,
            last_observation_at=last_obs,
            missing_fraction=quality.missing_fraction if quality else None,
            data_class=state.stream_data_class if state else None,
            input_quality=quality,
            last_simulation_id=state.last_simulation_id if state else None,
            last_prediction_at=state.last_prediction_at if state else None,
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Trajectory Prediction
    # ------------------------------------------------------------------

    async def predict_trajectory(
        self, request: TrajectoryRequest
    ) -> TrajectoryResult:
        """
        Generate a future trajectory for one scenario.
        Runs PyTorch inference in a thread pool.
        """
        self._require_available()

        _, safety_warnings = validate_trajectory_request(request)

        # Push observations to patient state
        state = self._state_store.get_or_create(request.patient_id)
        for obs in request.observation_history:
            self.push_observation(
                patient_id=request.patient_id,
                observation=obs,
                static_features=request.static_features,
            )

        if self._isolated:
            raw = await self._isolated.predict(
                request.model_dump(mode="json")
            )
            result = TrajectoryResult.model_validate(raw)
        else:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                lambda: build_trajectory(
                    bundle=self._bundle,
                    patient_state=state,
                    scenario=request.scenario,
                    adapter=self._adapter,
                    horizon_steps=request.horizon_steps,
                    deterministic=True,
                ),
            )
        state.last_prediction_at = datetime.utcnow()

        return result

    # ------------------------------------------------------------------
    # Counterfactual Simulation
    # ------------------------------------------------------------------

    def _observations_from_state(self, patient_id: str) -> List:
        """Rebuild request observations from live-ingested state (Kafka bridge)."""
        from .schemas import ClinicalObservation

        state = self._state_store.get(patient_id)
        if not state or not state.history:
            return []
        out: List[ClinicalObservation] = []
        for rec in state.history:
            if rec.raw_obs is None:
                continue
            if isinstance(rec.raw_obs, ClinicalObservation):
                out.append(rec.raw_obs)
            else:
                out.append(ClinicalObservation.model_validate(rec.raw_obs))
        return out

    def _merge_simulation_request(self, request: SimulationRequest) -> SimulationRequest:
        if request.observation_history:
            return request
        server_obs = self._observations_from_state(request.patient_id)
        if not server_obs:
            return request
        return request.model_copy(update={"observation_history": server_obs})

    async def run_simulation(
        self, request: SimulationRequest
    ) -> SimulationResult:
        """
        Run multiple counterfactual scenarios and cache the result.
        Runs PyTorch inference in a thread pool.
        """
        self._require_available()

        request = self._merge_simulation_request(request)
        _, safety_warnings = validate_simulation_request(request)

        # Synchronise patient state from request observations
        state = self._state_store.get_or_create(request.patient_id)
        for obs in request.observation_history:
            self.push_observation(
                patient_id=request.patient_id,
                observation=obs,
                static_features=request.static_features,
            )

        if self._isolated:
            raw = await self._isolated.simulate(
                request.model_dump(mode="json")
            )
            result = SimulationResult.model_validate(raw)
        else:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                lambda: run_simulation(
                    bundle=self._bundle,
                    patient_state=state,
                    scenarios=request.scenarios,
                    adapter=self._adapter,
                    horizon_steps=request.horizon_steps,
                ),
            )

        # Attach safety warnings
        result.safety_warnings = safety_warnings + result.safety_warnings

        # Cache the result
        self._cache_simulation(result)
        state.last_prediction_at = datetime.utcnow()

        return result

    # ------------------------------------------------------------------
    # Simulation retrieval
    # ------------------------------------------------------------------

    def get_simulation(self, simulation_id: str) -> Optional[SimulationResult]:
        return self._sim_cache.get(simulation_id)

    def get_patient_simulations(self, patient_id: str) -> List[SimulationResult]:
        return [
            s for s in self._sim_cache.values()
            if s.patient_id == patient_id
        ]

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _require_available(self) -> None:
        if not self.is_available:
            raise RuntimeError(
                "World Model is not available. "
                f"Reason: {self._init_error or 'checkpoints not loaded.'}"
            )

    def _cache_simulation(self, result: SimulationResult) -> None:
        """LRU-evict oldest if cache is full."""
        if len(self._sim_cache) >= MAX_SIMULATIONS_CACHED:
            self._sim_cache.popitem(last=False)
        self._sim_cache[result.simulation_id] = result
        self._sim_cache.move_to_end(result.simulation_id)
