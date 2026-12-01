"""Tests for common event schema and provenance."""

import pytest

from adapters.schema import (
    DataClass,
    attach_provenance,
    topic_for_event,
    validate_canonical_event,
    synthetic_subject_id_range,
)


def test_attach_provenance_admission():
    event = {
        "event_type": "ADMISSION",
        "event_time": "2110-01-01 00:00:00",
        "patient": {"subject_id": "90000001", "age": 70, "gender": "F"},
        "admission": {
            "hadm_id": "99000001",
            "type": "EMERGENCY",
            "location": "SYNTHETIC",
            "insurance": "X",
            "language": "EN",
            "marital_status": "U",
        },
        "discharge": {"time": None, "location": None},
    }
    validate_canonical_event(event)
    out = attach_provenance(
        event,
        plugin_id="synthetic-generator",
        data_class=DataClass.SYNTHETIC,
        simulation_time=event["event_time"],
    )
    assert out["provenance"]["data_class"] == "SYNTHETIC"
    assert topic_for_event(out) == "hospital-admissions"


def test_synthetic_id_range():
    lo, hi = synthetic_subject_id_range()
    assert lo == 90_000_000
    assert hi == 99_999_999