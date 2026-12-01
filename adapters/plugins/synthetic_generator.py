"""Continuous synthetic patient event generator."""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from adapters.base import BaseDataSourceAdapter
from adapters.publisher.kafka_event_publisher import KafkaEventPublisher
from adapters.schema import DataClass, synthetic_subject_id_range
from adapters.status import AdapterStatus, ConnectionState, RuntimeState

logger = logging.getLogger(__name__)

SYNTHETIC_SUBJECT_BASE = 90_000_001
SYNTHETIC_HADM_BASE = 99_000_001
SYNTHETIC_STAY_BASE = 88_000_001

LAB_PANEL_OFFSETS = (
    ("Lactate", 1),
    ("Creatinine", 2),
    ("Bilirubin, Total", 3),
    ("pCO2", 4),
)


def synthetic_labevent_id(
    plugin_id: str,
    run_id: str,
    subject_id: int,
    tick_seq: int,
    offset: int,
) -> str:
    """Deterministic lab ID for a single synthetic panel row.

    Scoped by run_id so generator restarts and repeated dataset runs do not
    reuse IDs. Compatible with backend LabTest.labevent_id (str) and frontend
    deduplication by exact string match.
    """
    safe_run = run_id.replace(":", "_")
    return f"{plugin_id}:{safe_run}:{subject_id}:t{tick_seq}:o{offset}"


@dataclass
class SyntheticPatient:
    subject_id: int
    hadm_id: int
    stay_id: int
    age: int
    gender: str
    admit_time: datetime
    phase: int = 0
    admitted: bool = False
    icu: bool = False
    comorbidities: dict[str, bool] = field(default_factory=dict)
    event_seq: int = 0


class SyntheticGeneratorAdapter(BaseDataSourceAdapter):
    plugin_id = "synthetic-generator"
    name = "Synthetic Patient Generator"
    description = (
        "Generates continuous, internally consistent SIMULATED clinical events "
        "(not real patient data)."
    )
    data_class = DataClass.SYNTHETIC.value
    version = "1.0.0"

    def __init__(self, kafka_config_path: str = "_data/kafka_config.json"):
        self.kafka_config_path = kafka_config_path
        self._publisher: Optional[KafkaEventPublisher] = None
        self._config: dict[str, Any] = {}
        self._runtime = RuntimeState.STOPPED
        self._connection = ConnectionState.DISCONNECTED
        self._paused = False
        self._last_error: Optional[str] = None
        self._tick_count = 0
        self._totals = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        self._patients: list[SyntheticPatient] = []
        self._rng = random.Random(42)
        self._run_id = ""

    def connect(self) -> None:
        self._publisher = KafkaEventPublisher(config_path=self.kafka_config_path)
        self._publisher.connect()
        self._connection = ConnectionState.CONNECTED

    def disconnect(self) -> None:
        if self._publisher:
            self._publisher.disconnect()
        self._publisher = None
        self._connection = ConnectionState.DISCONNECTED

    def configure(self, config: dict[str, Any]) -> None:
        self._config.update(config)

    def start(self, config: dict[str, Any]) -> None:
        self._config = {
            "patient_count": int(config.get("patient_count", 3)),
            "seed": int(config.get("seed", 42)),
            **config,
        }
        self._rng = random.Random(self._config["seed"])
        self._run_id = str(self._config.get("run_id") or uuid.uuid4().hex)
        self._patients = []
        self._tick_count = 0
        self._totals = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        self._paused = False
        self._runtime = RuntimeState.RUNNING
        if self._publisher:
            self._publisher.reset_stats()
        count = self._config["patient_count"]
        lo, hi = synthetic_subject_id_range()
        for i in range(count):
            sid = SYNTHETIC_SUBJECT_BASE + i
            if sid > hi:
                break
            self._patients.append(
                SyntheticPatient(
                    subject_id=sid,
                    hadm_id=SYNTHETIC_HADM_BASE + i,
                    stay_id=SYNTHETIC_STAY_BASE + i,
                    age=self._rng.randint(45, 85),
                    gender=self._rng.choice(["M", "F"]),
                    admit_time=datetime.utcnow(),
                    comorbidities=self._random_comorbidities(),
                )
            )
        logger.info("Synthetic generator started with %s patients", len(self._patients))

    def stop(self) -> None:
        self._runtime = RuntimeState.STOPPED
        if self._publisher:
            self._publisher.flush(5)

    def pause(self) -> None:
        self._paused = True
        self._runtime = RuntimeState.PAUSED

    def resume(self) -> None:
        self._paused = False
        self._runtime = RuntimeState.RUNNING

    def reset(self, config: Optional[dict[str, Any]] = None) -> None:
        self.stop()
        self.start(config or self._config)

    def get_status(self) -> AdapterStatus:
        stats = self._publisher.stats() if self._publisher else {}
        return AdapterStatus(
            plugin_id=self.plugin_id,
            name=self.name,
            description=self.description,
            connection=self._connection,
            runtime=self._runtime,
            data_class=self.data_class,
            last_error=self._last_error,
            tick_count=self._tick_count,
            totals=dict(self._totals),
            events_per_second=stats.get("events_per_second", 0.0),
            config=dict(self._config),
            paused=self._paused,
        )

    def _random_comorbidities(self) -> dict[str, bool]:
        keys = [
            "diabetes",
            "hypertension",
            "chronic_kidney_disease",
            "congestive_heart_failure",
            "copd",
            "cancer",
            "liver_disease",
        ]
        return {k: self._rng.random() < 0.25 for k in keys}

    def _clinical_context(self, patient: SyntheticPatient) -> dict:
        return {
            "comorbidities": patient.comorbidities,
            "age": patient.age,
            "gender": patient.gender,
            # Must match training label encoder classes (still SYNTHETIC via provenance).
            "admission_location": "EMERGENCY ROOM",
        }

    def _severity(self, patient: SyntheticPatient) -> float:
        return min(1.0, 0.2 + patient.phase * 0.12)

    def process_tick(
        self, window_start: str, window_end: str, simulation_time: str
    ) -> dict[str, int]:
        if self._runtime not in (RuntimeState.RUNNING,) or self._paused or not self._publisher:
            return {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}

        counts = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        event_time = simulation_time
        proc = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            for patient in self._patients:
                ctx = self._clinical_context(patient)

                if not patient.admitted:
                    admission = {
                        "event_type": "ADMISSION",
                        "event_time": event_time,
                        "processing_time": proc,
                        "patient": {
                            "subject_id": str(patient.subject_id),
                            "age": patient.age,
                            "gender": patient.gender,
                        },
                        "admission": {
                            "hadm_id": str(patient.hadm_id),
                            "type": "EMERGENCY",
                            "location": "EMERGENCY ROOM",
                            "insurance": "SYNTHETIC",
                            "language": "ENGLISH",
                            "marital_status": "UNKNOWN",
                        },
                        "discharge": {"time": None, "location": None},
                        "clinical_context": ctx,
                    }
                    self._publisher.publish(
                        admission,
                        plugin_id=self.plugin_id,
                        data_class=DataClass.SYNTHETIC,
                        plugin_version=self.version,
                        simulation_time=simulation_time,
                    )
                    patient.admitted = True
                    patient.admit_time = datetime.strptime(
                        event_time, "%Y-%m-%d %H:%M:%S"
                    )
                    counts["admissions"] += 1

                sev = self._severity(patient)
                patient.phase += 1

                vitals_batch = [
                    (220045, "Heart Rate", "bpm", 70 + sev * 50),
                    (220179, "Non Invasive Blood Pressure systolic", "mmHg", 115 - sev * 25),
                    (220180, "Non Invasive Blood Pressure diastolic", "mmHg", 70 - sev * 12),
                    (220052, "Arterial Blood Pressure mean", "mmHg", 78 - sev * 18),
                    (220277, "O2 saturation pulseoxymetry", "%", 97 - sev * 8),
                    (223761, "Temperature Fahrenheit", "°F", 98.4 + sev * 3),
                    (220210, "Respiratory Rate", "breaths/min", 16 + sev * 10),
                    (223901, "GCS Total", "score", 15 - sev * 4),
                ]
                for itemid, label, unit, base in vitals_batch:
                    value = base + self._rng.uniform(-2, 2)
                    chart = {
                        "event_type": "CHARTEVENT",
                        "event_time": event_time,
                        "processing_time": proc,
                        "patient": {"subject_id": str(patient.subject_id)},
                        "admission": {"hadm_id": str(patient.hadm_id)},
                        "icu_stay": {
                            "stay_id": str(patient.stay_id),
                            "first_careunit": "SYNTHETIC MICU",
                            "last_careunit": "SYNTHETIC MICU",
                            "los_days": patient.phase * 0.25,
                        },
                        "chartevent": {
                            "itemid": itemid,
                            "label": label,
                            "category": "Vitals",
                            "param_type": "Numeric",
                            "value_text": None,
                            "value_numeric": round(value, 2),
                            "unit": unit,
                        },
                        "clinical_context": ctx,
                    }
                    self._publisher.publish(
                        chart,
                        plugin_id=self.plugin_id,
                        data_class=DataClass.SYNTHETIC,
                        plugin_version=self.version,
                        simulation_time=simulation_time,
                    )
                    counts["vitals"] += 1

                tick_seq = patient.event_seq
                lactate = 1.2 + sev * 4.5
                creatinine = 0.9 + sev * 2.2
                bilirubin = 0.6 + sev * 3.5
                paco2 = 40 + sev * 12

                def publish_lab(
                    labevent_id: str,
                    itemid: int,
                    test_name: str,
                    value_numeric: float,
                    unit: str,
                    ref_lo: float,
                    ref_hi: float,
                ) -> None:
                    flag = "ABNORMAL" if value_numeric > ref_hi or value_numeric < ref_lo else "NORMAL"
                    payload = {
                        "event_type": "LAB_RESULT",
                        "event_time": event_time,
                        "processing_time": proc,
                        "patient": {"subject_id": str(patient.subject_id)},
                        "admission": {"hadm_id": str(patient.hadm_id)},
                        "lab": {
                            "labevent_id": labevent_id,
                            "itemid": itemid,
                            "test_name": test_name,
                            "value_numeric": round(value_numeric, 2),
                            "unit": unit,
                            "ref_range_lower": ref_lo,
                            "ref_range_upper": ref_hi,
                            "flag": flag,
                            "category": "Chemistry",
                        },
                        "clinical_context": ctx,
                    }
                    self._publisher.publish(
                        payload,
                        plugin_id=self.plugin_id,
                        data_class=DataClass.SYNTHETIC,
                        plugin_version=self.version,
                        simulation_time=simulation_time,
                    )

                panel = (
                    (50813, "Lactate", lactate, "mmol/L", 0.5, 2.2),
                    (50912, "Creatinine", creatinine, "mg/dL", 0.6, 1.2),
                    (50885, "Bilirubin, Total", bilirubin, "mg/dL", 0.1, 1.2),
                    (50818, "pCO2", paco2, "mm Hg", 35, 45),
                )
                for (itemid, test_name, value, unit, ref_lo, ref_hi), (_, offset) in zip(
                    panel, LAB_PANEL_OFFSETS, strict=True
                ):
                    labevent_id = synthetic_labevent_id(
                        self.plugin_id,
                        self._run_id,
                        patient.subject_id,
                        tick_seq,
                        offset,
                    )
                    publish_lab(
                        labevent_id,
                        itemid,
                        test_name,
                        value,
                        unit,
                        ref_lo,
                        ref_hi,
                    )
                counts["labs"] += 4

                if patient.phase >= 3 and not patient.icu:
                    icu = {
                        "event_type": "ICU_ADMISSION",
                        "event_time": event_time,
                        "processing_time": proc,
                        "patient": {"subject_id": str(patient.subject_id)},
                        "admission": {"hadm_id": str(patient.hadm_id)},
                        "icu_stay": {
                            "stay_id": str(patient.stay_id),
                            "first_careunit": "SYNTHETIC MICU",
                            "last_careunit": "SYNTHETIC MICU",
                            "intime": event_time,
                            "outtime": None,
                            "los_days": 0.0,
                            "status": "ACTIVE",
                            "is_transfer": False,
                        },
                        "clinical_context": ctx,
                    }
                    self._publisher.publish(
                        icu,
                        plugin_id=self.plugin_id,
                        data_class=DataClass.SYNTHETIC,
                        plugin_version=self.version,
                        simulation_time=simulation_time,
                    )
                    patient.icu = True
                    counts["icu"] += 1

                patient.event_seq += 1

            self._publisher.flush(5)
            self._tick_count += 1
            for k, v in counts.items():
                self._totals[k] += v
        except Exception as exc:
            self._last_error = str(exc)
            self._runtime = RuntimeState.ERROR
            logger.exception("Synthetic generator tick failed")
            raise

        return counts