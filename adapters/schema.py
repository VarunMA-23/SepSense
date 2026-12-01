"""Common event envelope: validation, provenance, topic routing."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

TOPIC_BY_EVENT_TYPE = {
    "ADMISSION": "hospital-admissions",
    "LAB_RESULT": "patient-labs",
    "ICU_ADMISSION": "icu-admissions",
    "CHARTEVENT": "patient-vitals",
    "SEPSIS_ALERT": "sepsis-alerts",
    "CLINICAL_RECOMMENDATION": "clinical-recommendations",
}

REQUIRED_FIELDS = {
    "ADMISSION": ("event_type", "event_time", "patient", "admission"),
    "LAB_RESULT": ("event_type", "event_time", "patient", "lab"),
    "ICU_ADMISSION": ("event_type", "event_time", "patient", "icu_stay"),
    "CHARTEVENT": ("event_type", "event_time", "patient", "chartevent"),
}


class DataClass(str, Enum):
    SYNTHETIC = "SYNTHETIC"
    REPLAY = "REPLAY"
    LIVE = "LIVE"
    EXTERNAL = "EXTERNAL"


class EventProvenance(BaseModel):
    plugin_id: str
    plugin_version: str = "1.0.0"
    data_class: DataClass
    simulation_time: Optional[str] = None
    published_at: Optional[str] = None


class SyntheticClinicalContext(BaseModel):
    """Carried on synthetic events so ML can avoid MIMIC SQLite lookups."""

    comorbidities: dict[str, bool] = Field(default_factory=dict)
    age: Optional[int] = None
    gender: Optional[str] = None
    admission_location: Optional[str] = None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_canonical_event(event: dict[str, Any]) -> None:
    event_type = event.get("event_type")
    if not event_type or event_type not in REQUIRED_FIELDS:
        raise ValueError(f"Unsupported or missing event_type: {event_type}")
    for key in REQUIRED_FIELDS[event_type]:
        if key not in event:
            raise ValueError(f"Missing required field '{key}' for {event_type}")


def attach_provenance(
    event: dict[str, Any],
    *,
    plugin_id: str,
    data_class: DataClass,
    plugin_version: str = "1.0.0",
    simulation_time: Optional[str] = None,
) -> dict[str, Any]:
    out = dict(event)
    out["provenance"] = EventProvenance(
        plugin_id=plugin_id,
        plugin_version=plugin_version,
        data_class=data_class,
        simulation_time=simulation_time or event.get("event_time"),
        published_at=utc_now_iso(),
    ).model_dump()
    return out


def topic_for_event(event: dict[str, Any]) -> str:
    event_type = event.get("event_type")
    topic = TOPIC_BY_EVENT_TYPE.get(event_type)
    if not topic:
        raise ValueError(f"No Kafka topic mapped for event_type={event_type}")
    return topic


def is_synthetic(event_data: dict[str, Any]) -> bool:
    prov = event_data.get("provenance") or {}
    return prov.get("data_class") == DataClass.SYNTHETIC.value


def synthetic_subject_id_range() -> tuple[int, int]:
    """Reserved IDs for synthetic patients (not in MIMIC demo)."""
    return 90_000_000, 99_999_999