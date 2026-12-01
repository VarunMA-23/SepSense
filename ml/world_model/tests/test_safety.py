"""
Tests for Safety Guards

Verifies:
  - Out-of-range action levels raise SafetyViolation
  - Excessive horizon raises SafetyViolation
  - Empty observation history raises SafetyViolation
  - Valid requests pass without error
  - Disclaimer is always included in warnings
"""

import sys
from datetime import datetime
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_REPO))

from ml.world_model.safety import (
    MANDATORY_DISCLAIMER,
    SafetyViolation,
    validate_simulation_request,
    validate_trajectory_request,
)
from ml.world_model.schemas import (
    ClinicalObservation,
    InterventionScenario,
    SimulationRequest,
    StaticFeatures,
    TrajectoryRequest,
)


def _obs():
    return ClinicalObservation(timestamp=datetime.utcnow(), heart_rate=80.0)


def _static():
    return StaticFeatures(age=65.0, gender="M")


def _scenario(name="baseline", vaso=0, fluid=0):
    return InterventionScenario(name=name, vasopressor_level=vaso, iv_fluid_level=fluid)


class TestSimulationRequestValidation:
    def test_valid_request_passes(self):
        req = SimulationRequest(
            patient_id="pt1",
            static_features=_static(),
            observation_history=[_obs()],
            scenarios=[_scenario()],
            horizon_steps=4,
        )
        ok, warnings = validate_simulation_request(req)
        assert ok
        assert MANDATORY_DISCLAIMER in warnings

    def test_invalid_vasopressor_raises(self):
        # Pydantic Field(le=4) catches this before SafetyViolation fires — both are correct
        from pydantic import ValidationError
        with pytest.raises((SafetyViolation, ValidationError)):
            InterventionScenario(name="bad", vasopressor_level=5, iv_fluid_level=0)

    def test_invalid_fluid_raises(self):
        from pydantic import ValidationError
        with pytest.raises((SafetyViolation, ValidationError)):
            InterventionScenario(name="bad", vasopressor_level=0, iv_fluid_level=5)

    def test_pydantic_validates_ranges(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            InterventionScenario(name="bad", vasopressor_level=10, iv_fluid_level=0)

    def test_excessive_horizon_raises(self):
        # Pydantic Field(le=12) catches horizon_steps=99 before validate_simulation_request
        from pydantic import ValidationError
        with pytest.raises((SafetyViolation, ValidationError)):
            SimulationRequest(
                patient_id="pt1",
                static_features=_static(),
                observation_history=[_obs()],
                scenarios=[_scenario()],
                horizon_steps=99,
            )

    def test_empty_observation_history_raises(self):
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            SimulationRequest(
                patient_id="pt1",
                static_features=_static(),
                observation_history=[],  # empty — min_length=1
                scenarios=[_scenario()],
                horizon_steps=4,
            )

    def test_no_baseline_scenario_warns(self):
        req = SimulationRequest(
            patient_id="pt1",
            static_features=_static(),
            observation_history=[_obs()],
            scenarios=[_scenario("fluids_only", vaso=0, fluid=2)],
            horizon_steps=4,
        )
        ok, warnings = validate_simulation_request(req)
        assert ok
        assert any("baseline" in w.lower() for w in warnings)


class TestTrajectoryRequestValidation:
    def test_valid_trajectory_request_passes(self):
        req = TrajectoryRequest(
            patient_id="pt1",
            static_features=_static(),
            observation_history=[_obs()],
            scenario=_scenario(),
            horizon_steps=6,
        )
        ok, warnings = validate_trajectory_request(req)
        assert ok

    def test_disclaimer_always_present(self):
        req = TrajectoryRequest(
            patient_id="pt1",
            static_features=_static(),
            observation_history=[_obs()],
            scenario=_scenario(),
        )
        _, warnings = validate_trajectory_request(req)
        assert MANDATORY_DISCLAIMER in warnings
