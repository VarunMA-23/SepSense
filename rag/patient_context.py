"""
Patient Context Engine for SepSense Clinical RAG Copilot.

Maintains isolated, temporally aware clinical state per patient (subject_id)
from existing streaming events (admissions, vitals, labs, ICU stays, sepsis
alerts, and optional World Model predictions).

Never treats missing values as zero. Explicitly distinguishes:
- Observed clinical values (vitals, labs)
- Derived clinical indicators (SOFA-related flags, shock index)
- Model predictions (XGBoost sepsis risk)
- Simulated trajectories (World Model)
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

from rag.context_schemas import (
    ClinicalEventSummary,
    ClinicalStateSnapshot,
    DataSourceType,
    DerivedIndicator,
    ParameterObservation,
    RiskLevelType,
    RiskPoint,
    RiskTrajectory,
    TrendDirection,
    WorldModelSummary,
)

logger = logging.getLogger(__name__)

# Vital sign mappings (aligned with backend/api/world_model_bridge.py & MIMIC)
VITAL_BY_ITEMID: Dict[int, str] = {
    220045: "heart_rate",
    220179: "sbp",
    220050: "sbp",
    220180: "dbp",
    220051: "dbp",
    220052: "map",
    220210: "resp_rate",
    220277: "spo2",
    223901: "gcs",
    220739: "gcs",
    223761: "temperature_f",
    223762: "temperature",
}

VITAL_BY_LABEL: Dict[str, str] = {
    "heart rate": "heart_rate",
    "non invasive blood pressure systolic": "sbp",
    "arterial blood pressure systolic": "sbp",
    "systolic blood pressure": "sbp",
    "non invasive blood pressure diastolic": "dbp",
    "arterial blood pressure diastolic": "dbp",
    "diastolic blood pressure": "dbp",
    "arterial blood pressure mean": "map",
    "non invasive blood pressure mean": "map",
    "mean arterial pressure": "map",
    "respiratory rate": "resp_rate",
    "o2 saturation pulseoxymetry": "spo2",
    "o2 saturation": "spo2",
    "spo2": "spo2",
    "gcs total": "gcs",
    "temperature fahrenheit": "temperature_f",
    "temperature celsius": "temperature",
    "temperature": "temperature",
}

LAB_BY_TEST: Dict[str, str] = {
    "lactate": "lactate",
    "lactic acid": "lactate",
    "wbc": "wbc",
    "white blood cells": "wbc",
    "white blood cell count": "wbc",
    "platelet count": "platelets",
    "platelets": "platelets",
    "creatinine": "creatinine",
    "bilirubin, total": "bilirubin",
    "total bilirubin": "bilirubin",
    "bilirubin": "bilirubin",
    "pco2": "paco2",
    "paco2": "paco2",
}

KEY_VITALS = ("heart_rate", "sbp", "dbp", "map", "resp_rate", "spo2", "temperature")
KEY_LABS = ("lactate", "wbc", "platelets", "creatinine", "bilirubin")

PARAMETER_LABELS: Dict[str, str] = {
    "heart_rate": "Heart Rate",
    "sbp": "Systolic BP",
    "dbp": "Diastolic BP",
    "map": "Mean Arterial Pressure",
    "resp_rate": "Respiratory Rate",
    "spo2": "SpO2",
    "temperature": "Temperature",
    "gcs": "GCS Total",
    "lactate": "Lactate",
    "wbc": "WBC",
    "platelets": "Platelets",
    "creatinine": "Creatinine",
    "bilirubin": "Bilirubin",
    "paco2": "PaCO2",
}

DEFAULT_UNITS: Dict[str, str] = {
    "heart_rate": "bpm",
    "sbp": "mmHg",
    "dbp": "mmHg",
    "map": "mmHg",
    "resp_rate": "breaths/min",
    "spo2": "%",
    "temperature": "°C",
    "lactate": "mmol/L",
    "wbc": "K/uL",
    "platelets": "K/uL",
    "creatinine": "mg/dL",
    "bilirubin": "mg/dL",
    "paco2": "mmHg",
}

# Reference ranges (low, high) and sudden-change absolute thresholds
REFERENCE_RANGES: Dict[str, Tuple[Optional[float], Optional[float], float, float]] = {
    # param: (low_normal, high_normal, stable_eps, sudden_delta)
    "heart_rate": (50.0, 100.0, 3.0, 20.0),
    "sbp": (90.0, 180.0, 5.0, 20.0),
    "dbp": (50.0, 110.0, 4.0, 15.0),
    "map": (65.0, 110.0, 4.0, 15.0),
    "resp_rate": (10.0, 22.0, 2.0, 6.0),
    "spo2": (92.0, 100.0, 1.0, 4.0),
    "temperature": (36.0, 38.3, 0.2, 1.0),
    "gcs": (14.0, 15.0, 0.5, 2.0),
    "lactate": (0.4, 2.0, 0.2, 1.0),
    "wbc": (4.0, 12.0, 0.5, 4.0),
    "platelets": (150.0, 450.0, 10.0, 50.0),
    "creatinine": (0.5, 1.2, 0.1, 0.5),
    "bilirubin": (0.1, 1.2, 0.2, 1.0),
    "paco2": (35.0, 45.0, 2.0, 8.0),
}


def parse_timestamp(ts: Optional[str]) -> datetime:
    """Parse ISO or space-separated timestamps safely into naive UTC datetime."""
    if not ts:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    text = ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except ValueError:
        return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalize_data_source(raw_class: Optional[str]) -> DataSourceType:
    if not raw_class:
        return "UNKNOWN"
    upper = raw_class.strip().upper()
    if upper == "SYNTHETIC":
        return "SYNTHETIC"
    if upper in ("REPLAY", "MIMIC"):
        return "MIMIC"
    if upper == "LIVE":
        return "LIVE"
    if upper == "EXTERNAL":
        return "EXTERNAL"
    return "UNKNOWN"


def _evaluate_abnormality(param: str, value: float) -> Tuple[bool, Optional[str]]:
    bounds = REFERENCE_RANGES.get(param)
    if not bounds:
        return False, None
    low, high, _, _ = bounds
    if low is not None and value < low:
        return True, f"below normal (< {low})"
    if high is not None and value > high:
        return True, f"above normal (> {high})"
    return False, None


@dataclass
class _TimedValue:
    timestamp: str
    dt: datetime
    value: float
    unit: Optional[str] = None
    flag: Optional[str] = None


@dataclass
class _PatientRecord:
    patient_id: str
    hadm_id: Optional[str] = None
    age: Optional[int] = None
    gender: Optional[str] = None
    admission_location: Optional[str] = None
    comorbidities: Dict[str, bool] = field(default_factory=dict)
    data_source: DataSourceType = "UNKNOWN"
    simulation_status: str = "active"
    simulation_timestamp: Optional[str] = None
    context_version: int = 0
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    vitals_history: Dict[str, Deque[_TimedValue]] = field(default_factory=dict)
    labs_history: Dict[str, Deque[_TimedValue]] = field(default_factory=dict)
    risk_history: Deque[RiskPoint] = field(default_factory=lambda: deque(maxlen=50))
    events: Deque[ClinicalEventSummary] = field(default_factory=lambda: deque(maxlen=40))
    world_model: WorldModelSummary = field(default_factory=WorldModelSummary)

    last_assessed_version: int = -1
    last_snapshot: Optional[ClinicalStateSnapshot] = None


class PatientContextEngine:
    """
    Stateful, patient-isolated context builder for the Clinical RAG Copilot.

    Thread/asyncio-safe within the single-process FastAPI event loop.
    """

    def __init__(self, outdated_threshold_seconds: float = 14400.0):
        self._patients: Dict[str, _PatientRecord] = {}
        self.outdated_threshold_seconds = outdated_threshold_seconds

    def _get_or_create(self, patient_id: str) -> _PatientRecord:
        pid = str(patient_id).strip()
        if not pid:
            raise ValueError("patient_id must be non-empty")
        if pid not in self._patients:
            self._patients[pid] = _PatientRecord(patient_id=pid)
        return self._patients[pid]

    def has_patient(self, patient_id: str) -> bool:
        return str(patient_id).strip() in self._patients

    def all_patient_ids(self) -> List[str]:
        return list(self._patients.keys())

    def clear_patient(self, patient_id: str) -> None:
        self._patients.pop(str(patient_id).strip(), None)

    def set_simulation_status(self, status: str, patient_id: Optional[str] = None) -> None:
        if patient_id:
            if self.has_patient(patient_id):
                self._patients[str(patient_id).strip()].simulation_status = status
        else:
            for rec in self._patients.values():
                rec.simulation_status = status

    # ------------------------------------------------------------------
    # Event ingestion handlers
    # ------------------------------------------------------------------

    def on_admission(self, event_data: dict) -> Optional[str]:
        patient = event_data.get("patient") or {}
        pid = str(patient.get("subject_id") or "").strip()
        if not pid:
            return None

        rec = self._get_or_create(pid)
        admission = event_data.get("admission") or {}
        if admission.get("hadm_id"):
            rec.hadm_id = str(admission["hadm_id"])
        if patient.get("age") is not None:
            rec.age = int(patient["age"])
        if patient.get("gender"):
            rec.gender = str(patient["gender"])
        if admission.get("location"):
            rec.admission_location = str(admission["location"])

        ctx = event_data.get("clinical_context") or {}
        if ctx.get("comorbidities"):
            rec.comorbidities.update(
                {k: bool(v) for k, v in ctx["comorbidities"].items()}
            )
        if rec.age is None and ctx.get("age") is not None:
            rec.age = int(ctx["age"])

        self._update_provenance(rec, event_data)
        ts = event_data.get("event_time") or rec.updated_at
        rec.events.append(
            ClinicalEventSummary(
                timestamp=ts,
                event_type="ADMISSION",
                summary=f"Admitted ({admission.get('type', 'UNKNOWN')}) at {admission.get('location', 'UNKNOWN')}",
                is_abnormal=False,
            )
        )
        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def on_icu(self, event_data: dict) -> Optional[str]:
        patient = event_data.get("patient") or {}
        pid = str(patient.get("subject_id") or "").strip()
        if not pid:
            return None

        rec = self._get_or_create(pid)
        admission = event_data.get("admission") or {}
        if admission.get("hadm_id"):
            rec.hadm_id = str(admission["hadm_id"])
        self._update_provenance(rec, event_data)

        icu = event_data.get("icu_stay") or {}
        ts = event_data.get("event_time") or icu.get("intime") or rec.updated_at
        careunit = icu.get("first_careunit") or icu.get("last_careunit") or "ICU"
        rec.events.append(
            ClinicalEventSummary(
                timestamp=ts,
                event_type="ICU_ADMISSION",
                summary=f"ICU transfer/stay: {careunit}",
                is_abnormal=True,
            )
        )
        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def on_vitals(self, event_data: dict) -> Optional[str]:
        patient = event_data.get("patient") or {}
        pid = str(patient.get("subject_id") or "").strip()
        if not pid:
            return None

        ce = event_data.get("chartevent") or {}
        val = ce.get("value_numeric")
        if val is None:
            return None

        field_key = VITAL_BY_ITEMID.get(ce.get("itemid"))
        if not field_key:
            label = (ce.get("label") or "").lower().strip()
            field_key = VITAL_BY_LABEL.get(label)
        if not field_key:
            return None

        numeric_val = float(val)
        unit = ce.get("unit")
        if field_key == "temperature_f":
            field_key = "temperature"
            numeric_val = round((numeric_val - 32.0) * 5.0 / 9.0, 2)
            unit = "°C"
        elif field_key == "temperature":
            u_low = (unit or "").lower()
            l_low = (ce.get("label") or "").lower()
            if "fahrenheit" in l_low or "°f" in u_low or u_low == "f":
                numeric_val = round((numeric_val - 32.0) * 5.0 / 9.0, 2)
                unit = "°C"

        rec = self._get_or_create(pid)
        admission = event_data.get("admission") or {}
        if admission.get("hadm_id"):
            rec.hadm_id = str(admission["hadm_id"])
        if patient.get("age") is not None and rec.age is None:
            rec.age = int(patient["age"])
        self._update_provenance(rec, event_data)

        ts = str(event_data.get("event_time") or datetime.now(timezone.utc).isoformat())
        dt = parse_timestamp(ts)
        buf = rec.vitals_history.setdefault(field_key, deque(maxlen=50))
        # Deduplicate identical timestamp + value
        if buf and buf[-1].timestamp == ts and buf[-1].value == numeric_val:
            return pid

        buf.append(_TimedValue(timestamp=ts, dt=dt, value=numeric_val, unit=unit))

        is_abn, reason = _evaluate_abnormality(field_key, numeric_val)
        if is_abn:
            rec.events.append(
                ClinicalEventSummary(
                    timestamp=ts,
                    event_type="ABNORMAL_VITAL",
                    summary=f"{PARAMETER_LABELS.get(field_key, field_key)}: {numeric_val:.1f} {unit or DEFAULT_UNITS.get(field_key, '')} ({reason})",
                    is_abnormal=True,
                )
            )

        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def on_lab(self, event_data: dict) -> Optional[str]:
        patient = event_data.get("patient") or {}
        pid = str(patient.get("subject_id") or "").strip()
        if not pid:
            return None

        lab = event_data.get("lab") or {}
        val = lab.get("value_numeric")
        if val is None:
            return None

        raw_name = (lab.get("test_name") or "").strip()
        if not raw_name:
            return None
        field_key = LAB_BY_TEST.get(raw_name.lower(), raw_name.lower().replace(" ", "_"))
        numeric_val = float(val)
        unit = lab.get("unit")
        flag = lab.get("flag")

        rec = self._get_or_create(pid)
        admission = event_data.get("admission") or {}
        if admission.get("hadm_id"):
            rec.hadm_id = str(admission["hadm_id"])
        if patient.get("age") is not None and rec.age is None:
            rec.age = int(patient["age"])
        self._update_provenance(rec, event_data)

        ts = str(event_data.get("event_time") or datetime.now(timezone.utc).isoformat())
        dt = parse_timestamp(ts)
        buf = rec.labs_history.setdefault(field_key, deque(maxlen=50))
        if buf and buf[-1].timestamp == ts and buf[-1].value == numeric_val:
            return pid

        buf.append(
            _TimedValue(timestamp=ts, dt=dt, value=numeric_val, unit=unit, flag=flag)
        )

        is_abn, reason = _evaluate_abnormality(field_key, numeric_val)
        if flag and flag.upper() == "ABNORMAL":
            is_abn = True
        if is_abn:
            rec.events.append(
                ClinicalEventSummary(
                    timestamp=ts,
                    event_type="ABNORMAL_LAB",
                    summary=f"{PARAMETER_LABELS.get(field_key, raw_name)}: {numeric_val:.2f} {unit or DEFAULT_UNITS.get(field_key, '')} ({reason or 'flagged abnormal'})",
                    is_abnormal=True,
                )
            )

        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def on_sepsis_alert(self, event_data: dict) -> Optional[str]:
        patient = event_data.get("patient") or {}
        pid = str(patient.get("subject_id") or "").strip()
        if not pid:
            return None

        pred = event_data.get("prediction") or {}
        prob = pred.get("sepsis_probability")
        if prob is None:
            return None

        rec = self._get_or_create(pid)
        admission = event_data.get("admission") or {}
        if admission.get("hadm_id"):
            rec.hadm_id = str(admission["hadm_id"])
        if patient.get("age") is not None and rec.age is None:
            rec.age = int(patient["age"])
        self._update_provenance(rec, event_data)

        ts = str(event_data.get("event_time") or datetime.now(timezone.utc).isoformat())
        risk_level: RiskLevelType = str(pred.get("risk_level") or "UNKNOWN").upper()  # type: ignore[assignment]
        if risk_level not in ("LOW", "MEDIUM", "HIGH", "CRITICAL", "UNKNOWN"):
            risk_level = "UNKNOWN"
        sofa = pred.get("sofa_score")

        if rec.risk_history and rec.risk_history[-1].timestamp == ts:
            return pid

        rec.risk_history.append(
            RiskPoint(
                timestamp=ts,
                sepsis_probability=float(prob),
                risk_level=risk_level,
                sofa_score=float(sofa) if sofa is not None else None,
            )
        )
        rec.events.append(
            ClinicalEventSummary(
                timestamp=ts,
                event_type="SEPSIS_ALERT",
                summary=f"Sepsis risk {float(prob):.1%} ({risk_level})"
                + (f", SOFA {float(sofa):.1f}" if sofa is not None else ""),
                is_abnormal=risk_level in ("HIGH", "CRITICAL"),
            )
        )
        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def on_world_model_update(self, event_data: dict) -> Optional[str]:
        """Store simulated World Model trajectory separately from live observations."""
        pid = str(event_data.get("patient_id") or "").strip()
        if not pid:
            return None

        rec = self._get_or_create(pid)
        trajectory = event_data.get("trajectory") or event_data.get("predicted_trajectory") or []
        signals = event_data.get("deterioration_signals") or []
        horizon = event_data.get("horizon_hours")

        # Compare against current observed risk if available
        comparison = None
        if trajectory and rec.risk_history:
            latest_obs_risk = rec.risk_history[-1].sepsis_probability
            final_pred = trajectory[-1].get("sepsis_risk") if isinstance(trajectory[-1], dict) else None
            if final_pred is not None:
                diff = float(final_pred) - latest_obs_risk
                direction = "higher" if diff > 0.05 else "lower" if diff < -0.05 else "similar"
                comparison = (
                    f"Simulated {horizon or '?'}h risk ({float(final_pred):.1%}) is "
                    f"{direction} than latest observed XGBoost risk ({latest_obs_risk:.1%})."
                )

        rec.world_model = WorldModelSummary(
            available=True,
            is_simulated=True,
            horizon_hours=float(horizon) if horizon is not None else None,
            predicted_risk_trajectory=trajectory[:12] if isinstance(trajectory, list) else [],
            predicted_deterioration_signals=[str(s) for s in signals[:8]],
            comparison_to_observed=comparison,
            generated_at=event_data.get("generated_at") or datetime.now(timezone.utc).isoformat(),
        )
        rec.context_version += 1
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        return pid

    def _update_provenance(self, rec: _PatientRecord, event_data: dict) -> None:
        prov = event_data.get("provenance") or {}
        if prov.get("data_class"):
            rec.data_source = _normalize_data_source(prov.get("data_class"))
        if prov.get("simulation_time"):
            rec.simulation_timestamp = str(prov["simulation_time"])
        elif event_data.get("event_time"):
            rec.simulation_timestamp = str(event_data["event_time"])

    # ------------------------------------------------------------------
    # Snapshot & Trend Analysis
    # ------------------------------------------------------------------

    def get_snapshot(
        self,
        patient_id: str,
        world_model_service: Any = None,
    ) -> Optional[ClinicalStateSnapshot]:
        """Build an immutable, temporally aware snapshot for a single patient."""
        pid = str(patient_id).strip()
        rec = self._patients.get(pid)
        if rec is None:
            return None

        ref_dt = parse_timestamp(rec.simulation_timestamp) if rec.simulation_timestamp else datetime.now(timezone.utc).replace(tzinfo=None)

        vitals: Dict[str, ParameterObservation] = {}
        outdated_params: List[str] = []

        for key, buf in rec.vitals_history.items():
            obs = self._build_parameter_obs(key, buf, ref_dt)
            vitals[key] = obs
            if obs.is_outdated:
                outdated_params.append(key)

        labs: Dict[str, ParameterObservation] = {}
        for key, buf in rec.labs_history.items():
            obs = self._build_parameter_obs(key, buf, ref_dt)
            labs[key] = obs
            if obs.is_outdated:
                outdated_params.append(key)

        missing_params: List[str] = [
            p for p in KEY_VITALS if p not in vitals
        ] + [
            p for p in KEY_LABS if p not in labs
        ]

        risk_traj = self._build_risk_trajectory(rec)
        derived = self._build_derived_indicators(vitals, labs, risk_traj)

        wm_summary = rec.world_model
        if not wm_summary.available and world_model_service is not None:
            wm_summary = self._read_world_model_service(pid, world_model_service, risk_traj)

        snapshot = ClinicalStateSnapshot(
            patient_id=rec.patient_id,
            hadm_id=rec.hadm_id,
            age=rec.age,
            gender=rec.gender,
            admission_location=rec.admission_location,
            comorbidities=dict(rec.comorbidities),
            data_source=rec.data_source,
            simulation_status=rec.simulation_status,
            simulation_timestamp=rec.simulation_timestamp,
            context_version=rec.context_version,
            updated_at=rec.updated_at,
            vitals=vitals,
            labs=labs,
            derived_indicators=derived,
            risk_trajectory=risk_traj,
            world_model=wm_summary,
            recent_events=list(reversed(list(rec.events)))[:15],
            missing_parameters=missing_params,
            outdated_parameters=outdated_params,
            meaningful_changes_since_last=[],
        )

        if rec.last_snapshot is not None:
            snapshot.meaningful_changes_since_last = self.detect_meaningful_changes(
                rec.last_snapshot, snapshot
            )

        return snapshot

    def mark_assessed(self, snapshot: ClinicalStateSnapshot) -> None:
        """Record that an assessment was generated for this snapshot version."""
        rec = self._patients.get(snapshot.patient_id)
        if rec is None:
            return
        rec.last_assessed_version = snapshot.context_version
        rec.last_snapshot = snapshot

    def should_reassess(
        self,
        patient_id: str,
        world_model_service: Any = None,
    ) -> Tuple[bool, bool, List[str]]:
        """
        Determine whether a patient needs reassessment.

        Returns:
            (should_reassess, is_urgent_priority, reasons)
        """
        snap = self.get_snapshot(patient_id, world_model_service=world_model_service)
        if snap is None:
            return False, False, []
        rec = self._patients[str(patient_id).strip()]

        # First assessment once we have at least some vitals/labs or risk
        if rec.last_snapshot is None:
            has_data = bool(snap.vitals or snap.labs or snap.risk_trajectory.history)
            return has_data, False, ["Initial patient assessment"] if has_data else []

        if snap.context_version <= rec.last_assessed_version:
            return False, False, []

        changes = self.detect_meaningful_changes(rec.last_snapshot, snap)
        if not changes:
            return False, False, []

        is_urgent = any(
            kw in msg.lower()
            for msg in changes
            for kw in ("critical", "high", "sudden", "lactate", "risk increased")
        )
        return True, is_urgent, changes

    @staticmethod
    def detect_meaningful_changes(
        prev: ClinicalStateSnapshot, curr: ClinicalStateSnapshot
    ) -> List[str]:
        """Identify clinically meaningful changes between two snapshots."""
        changes: List[str] = []

        # Risk changes
        pr = prev.risk_trajectory
        cr = curr.risk_trajectory
        if cr.current_risk_level != pr.current_risk_level and cr.current_risk_level != "UNKNOWN":
            changes.append(
                f"Risk level changed from {pr.current_risk_level} to {cr.current_risk_level}"
            )
        if cr.current_probability is not None and pr.current_probability is not None:
            diff = cr.current_probability - pr.current_probability
            if abs(diff) >= 0.10:
                direction = "increased" if diff > 0 else "decreased"
                changes.append(
                    f"Sepsis risk {direction} from {pr.current_probability:.1%} to {cr.current_probability:.1%}"
                )
        elif cr.current_probability is not None and pr.current_probability is None:
            changes.append(f"Initial sepsis risk computed: {cr.current_probability:.1%} ({cr.current_risk_level})")

        # Vital & Lab changes
        for group_name, prev_map, curr_map in (
            ("vital", prev.vitals, curr.vitals),
            ("lab", prev.labs, curr.labs),
        ):
            for key, c_obs in curr_map.items():
                p_obs = prev_map.get(key)
                if p_obs is None:
                    if c_obs.is_abnormal and c_obs.value is not None:
                        changes.append(
                            f"New abnormal {c_obs.label}: {c_obs.value} {c_obs.unit or ''}".strip()
                        )
                    continue
                if c_obs.is_sudden_change and c_obs.value != p_obs.value:
                    changes.append(
                        f"Sudden change in {c_obs.label}: {p_obs.value} -> {c_obs.value} {c_obs.unit or ''}".strip()
                    )
                elif c_obs.is_abnormal and not p_obs.is_abnormal:
                    changes.append(
                        f"{c_obs.label} became abnormal ({c_obs.value} {c_obs.unit or ''})".strip()
                    )

        return changes

    def _build_parameter_obs(
        self, key: str, buf: Deque[_TimedValue], ref_dt: datetime
    ) -> ParameterObservation:
        latest = buf[-1]
        prev = buf[-2] if len(buf) >= 2 else None
        bounds = REFERENCE_RANGES.get(key)
        stable_eps = bounds[2] if bounds else 0.05 * max(abs(latest.value), 1.0)
        sudden_thresh = bounds[3] if bounds else 0.25 * max(abs(latest.value), 1.0)

        delta: Optional[float] = None
        pct_change: Optional[float] = None
        trend: TrendDirection = "unknown"
        is_sudden = False

        if prev is not None:
            delta = round(latest.value - prev.value, 3)
            if abs(prev.value) > 1e-6:
                pct_change = round((delta / abs(prev.value)) * 100.0, 1)
            if delta > stable_eps:
                trend = "increasing"
            elif delta < -stable_eps:
                trend = "decreasing"
            else:
                trend = "stable"
            is_sudden = abs(delta) >= sudden_thresh

        is_abn, abn_reason = _evaluate_abnormality(key, latest.value)
        if not is_abn and latest.flag and latest.flag.upper() == "ABNORMAL":
            is_abn = True
            abn_reason = "flagged abnormal"

        is_persistent = False
        if is_abn and prev is not None:
            prev_abn, _ = _evaluate_abnormality(key, prev.value)
            if not prev_abn and prev.flag and prev.flag.upper() == "ABNORMAL":
                prev_abn = True
            is_persistent = prev_abn

        freshness_sec = max(0.0, (ref_dt - latest.dt).total_seconds())
        is_outdated = freshness_sec > self.outdated_threshold_seconds

        return ParameterObservation(
            parameter=key,
            label=PARAMETER_LABELS.get(key, key.replace("_", " ").title()),
            value=latest.value,
            previous_value=prev.value if prev else None,
            delta=delta,
            pct_change=pct_change,
            unit=latest.unit or DEFAULT_UNITS.get(key),
            trend=trend,
            is_sudden_change=is_sudden,
            is_abnormal=is_abn,
            is_persistent_abnormality=is_persistent,
            abnormality_reason=abn_reason,
            timestamp=latest.timestamp,
            freshness_seconds=round(freshness_sec, 1),
            is_outdated=is_outdated,
            observation_count=len(buf),
        )

    @staticmethod
    def _build_risk_trajectory(rec: _PatientRecord) -> RiskTrajectory:
        if not rec.risk_history:
            return RiskTrajectory()

        curr = rec.risk_history[-1]
        prev = rec.risk_history[-2] if len(rec.risk_history) >= 2 else None
        delta = (
            round(curr.sepsis_probability - prev.sepsis_probability, 4)
            if prev is not None
            else None
        )
        trend: TrendDirection = "unknown"
        if delta is not None:
            if delta > 0.03:
                trend = "increasing"
            elif delta < -0.03:
                trend = "decreasing"
            else:
                trend = "stable"

        return RiskTrajectory(
            current_probability=curr.sepsis_probability,
            previous_probability=prev.sepsis_probability if prev else None,
            delta=delta,
            current_risk_level=curr.risk_level,
            previous_risk_level=prev.risk_level if prev else "UNKNOWN",
            trend=trend,
            current_sofa_score=curr.sofa_score,
            previous_sofa_score=prev.sofa_score if prev else None,
            last_updated=curr.timestamp,
            history=list(rec.risk_history),
        )

    @staticmethod
    def _build_derived_indicators(
        vitals: Dict[str, ParameterObservation],
        labs: Dict[str, ParameterObservation],
        risk: RiskTrajectory,
    ) -> List[DerivedIndicator]:
        derived: List[DerivedIndicator] = []

        hr = vitals.get("heart_rate")
        sbp = vitals.get("sbp")
        if hr and hr.value is not None and sbp and sbp.value is not None and sbp.value > 0:
            si = round(hr.value / sbp.value, 2)
            interp = "Elevated (>= 0.9, hemodynamic stress)" if si >= 0.9 else "Within typical range (< 0.9)"
            derived.append(
                DerivedIndicator(
                    name="Shock Index (HR / SBP)",
                    value=si,
                    interpretation=interp,
                    timestamp=hr.timestamp or sbp.timestamp,
                )
            )

        if risk.current_sofa_score is not None:
            sofa_interp = (
                "Significant organ dysfunction (SOFA >= 2)"
                if risk.current_sofa_score >= 2
                else "Low SOFA (< 2)"
            )
            derived.append(
                DerivedIndicator(
                    name="SOFA Score (Derived)",
                    value=risk.current_sofa_score,
                    interpretation=sofa_interp,
                    timestamp=risk.last_updated,
                )
            )

        # Organ dysfunction flags from observed labs/vitals
        lactate = labs.get("lactate")
        if lactate and lactate.value is not None and lactate.value >= 2.0:
            derived.append(
                DerivedIndicator(
                    name="Hyperlactatemia Indicator",
                    value=lactate.value,
                    interpretation="Lactate >= 2.0 mmol/L suggests tissue hypoperfusion",
                    timestamp=lactate.timestamp,
                )
            )

        return derived

    @staticmethod
    def _read_world_model_service(
        patient_id: str,
        wm_service: Any,
        risk_traj: RiskTrajectory,
    ) -> WorldModelSummary:
        try:
            if not getattr(wm_service, "is_available", False):
                return WorldModelSummary(available=False)
            sims = wm_service.get_patient_simulations(patient_id)
            if not sims:
                return WorldModelSummary(available=True)
            latest = sims[-1]
            # Extract baseline scenario trajectory if present
            scenarios = getattr(latest, "scenarios", None) or []
            traj_points: List[Dict[str, Any]] = []
            horizon = None
            if scenarios:
                base = scenarios[0]
                horizon = getattr(base, "horizon_hours", None)
                for pt in getattr(base, "trajectory", [])[:12]:
                    traj_points.append(
                        {
                            "hour": getattr(pt, "hour", None),
                            "sepsis_risk": getattr(pt, "sepsis_risk", None),
                            "map": getattr(pt, "map", None),
                            "lactate": getattr(pt, "lactate", None),
                        }
                    )
            return WorldModelSummary(
                available=True,
                is_simulated=True,
                horizon_hours=horizon,
                predicted_risk_trajectory=traj_points,
                generated_at=datetime.now(timezone.utc).isoformat(),
            )
        except Exception as exc:
            logger.debug("Optional World Model read skipped: %s", exc)
            return WorldModelSummary(available=False)
