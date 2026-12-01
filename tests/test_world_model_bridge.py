"""Integration tests for StreamingWorldModelBridge (no PyTorch checkpoints)."""

from unittest.mock import MagicMock

from backend.api.world_model_bridge import StreamingWorldModelBridge, _fahrenheit_to_celsius
from ml.world_model.schemas import ClinicalObservation


class _StubService:
    def __init__(self):
        self.is_available = True
        self.calls = []

    def push_observation(self, patient_id, observation, static_features=None, **kwargs):
        self.calls.append((patient_id, observation, kwargs))


def test_temperature_fahrenheit_converted_to_celsius():
    assert abs(_fahrenheit_to_celsius(98.6) - 37.0) < 0.2


def test_bridge_aggregates_tick_and_pushes_once():
    service = _StubService()
    bridge = StreamingWorldModelBridge(service)
    bridge.on_admission(
        {
            "patient": {"subject_id": "90000001", "age": 70, "gender": "M"},
            "clinical_context": {"comorbidities": {"diabetes": True}},
            "provenance": {"data_class": "SYNTHETIC"},
        }
    )
    t1 = "2110-01-01 00:00:00"
    t2 = "2110-01-01 00:15:00"
    bridge.on_vitals(
        {
            "event_time": t1,
            "patient": {"subject_id": "90000001"},
            "chartevent": {"itemid": 220045, "label": "Heart Rate", "value_numeric": 88},
            "provenance": {"data_class": "SYNTHETIC"},
        }
    )
    bridge.on_vitals(
        {
            "event_time": t1,
            "patient": {"subject_id": "90000001"},
            "chartevent": {"itemid": 220052, "label": "Arterial Blood Pressure mean", "value_numeric": 72},
        }
    )
    bridge.on_lab(
        {
            "event_time": t1,
            "patient": {"subject_id": "90000001"},
            "lab": {"test_name": "Creatinine", "value_numeric": 1.1},
        }
    )
    bridge.on_vitals(
        {
            "event_time": t2,
            "patient": {"subject_id": "90000001"},
            "chartevent": {"itemid": 220045, "label": "Heart Rate", "value_numeric": 95},
        }
    )

    assert len(service.calls) == 1
    pid, obs, kwargs = service.calls[0]
    assert pid == "90000001"
    assert obs.heart_rate == 88.0
    assert obs.map == 72.0
    assert obs.creatinine == 1.1
    assert kwargs.get("data_class") == "SYNTHETIC"


def test_bridge_patient_isolation():
    service = _StubService()
    bridge = StreamingWorldModelBridge(service)
    bridge.on_vitals(
        {
            "event_time": "2110-01-01 00:00:00",
            "patient": {"subject_id": "90000001"},
            "chartevent": {"itemid": 220045, "value_numeric": 80, "label": "Heart Rate"},
        }
    )
    bridge.on_vitals(
        {
            "event_time": "2110-01-01 00:15:00",
            "patient": {"subject_id": "90000001"},
            "chartevent": {"itemid": 220045, "value_numeric": 81, "label": "Heart Rate"},
        }
    )
    bridge.on_vitals(
        {
            "event_time": "2110-01-01 00:00:00",
            "patient": {"subject_id": "90000002"},
            "chartevent": {"itemid": 220045, "value_numeric": 99, "label": "Heart Rate"},
        }
    )
    bridge.on_vitals(
        {
            "event_time": "2110-01-01 00:15:00",
            "patient": {"subject_id": "90000002"},
            "chartevent": {"itemid": 220045, "value_numeric": 100, "label": "Heart Rate"},
        }
    )
    pids = {c[0] for c in service.calls}
    assert pids == {"90000001", "90000002"}


def test_duplicate_timestamp_not_pushed_twice():
    service = _StubService()
    bridge = StreamingWorldModelBridge(service)

    def vitals(time, hr):
        bridge.on_vitals(
            {
                "event_time": time,
                "patient": {"subject_id": "90000001"},
                "chartevent": {"itemid": 220045, "label": "Heart Rate", "value_numeric": hr},
            }
        )

    vitals("2110-01-01 00:00:00", 80)
    vitals("2110-01-01 00:00:00", 80)
    vitals("2110-01-01 00:15:00", 85)
    assert len(service.calls) == 1