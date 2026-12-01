"""
Bridges live adapter/Kafka events into WorldModelService.push_observation().

One aggregated ClinicalObservation is pushed per (patient_id, event_time)
after vitals and labs for that tick are merged.

After each flush, if a broadcast_callback is registered, the bridge triggers
an async background simulation and streams the result to SSE subscribers.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, Optional, Set, Tuple

from ml.world_model.schemas import ClinicalObservation, StaticFeatures
from ml.world_model.service import WorldModelService

logger = logging.getLogger(__name__)

VITAL_BY_ITEMID = {
    220045: "heart_rate",
    220179: "sbp",
    220050: "sbp",
    220180: "dbp",
    220051: "dbp",
    220052: "map",
    220210: "resp_rate",
    220277: "spo2",
    223901: "gcs_total",
    220739: "gcs_total",
}

VITAL_BY_LABEL = {
    "heart rate": "heart_rate",
    "non invasive blood pressure systolic": "sbp",
    "arterial blood pressure systolic": "sbp",
    "non invasive blood pressure diastolic": "dbp",
    "arterial blood pressure diastolic": "dbp",
    "arterial blood pressure mean": "map",
    "non invasive blood pressure mean": "map",
    "respiratory rate": "resp_rate",
    "o2 saturation pulseoxymetry": "spo2",
    "o2 saturation": "spo2",
    "gcs total": "gcs_total",
    "temperature fahrenheit": "temperature_f",
    "temperature celsius": "temperature",
    "temperature": "temperature",
}

LAB_BY_TEST = {
    "creatinine": "creatinine",
    "bilirubin, total": "bilirubin",
    "platelet count": "platelets",
    "platelets": "platelets",
    "pco2": "paco2",
    "lactate": "lactate",
    "lactic acid": "lactate",
}


def _parse_event_time(event_time: str) -> datetime:
    if not event_time:
        return datetime.utcnow()
    normalized = event_time.replace(" ", "T", 1) if "T" not in event_time else event_time
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return datetime.utcnow()


def _fahrenheit_to_celsius(value: float) -> float:
    return (value - 32.0) * 5.0 / 9.0


@dataclass
class _ObservationBucket:
    timestamp: datetime
    fields: Dict[str, float] = field(default_factory=dict)
    provenance: Dict[str, Any] = field(default_factory=dict)


class StreamingWorldModelBridge:
    """
    Accumulates streaming events and pushes one observation per simulation step.

    Optional broadcast_callback: an async callable that accepts a dict and
    broadcasts it to world-model SSE subscribers.  When set, the bridge fires
    a background baseline simulation after every observation flush and streams
    the result.
    """

    def __init__(
        self,
        service: Optional[WorldModelService] = None,
        broadcast_callback: Optional[Callable[[dict], Coroutine]] = None,
    ):
        self.service = service
        self._broadcast_callback = broadcast_callback
        self._static: Dict[str, StaticFeatures] = {}
        self._provenance: Dict[str, Dict[str, Any]] = {}
        self._buckets: Dict[Tuple[str, str], _ObservationBucket] = {}
        self._pushed: Set[Tuple[str, str]] = set()

    def set_service(self, service: WorldModelService) -> None:
        self.service = service

    def set_broadcast_callback(
        self, callback: Callable[[dict], Coroutine]
    ) -> None:
        """Register (or replace) the async SSE broadcast callback."""
        self._broadcast_callback = callback

    def on_admission(self, event_data: dict) -> None:
        if not self.service or not self.service.is_available:
            return
        try:
            patient = event_data.get("patient") or {}
            pid = str(patient.get("subject_id", ""))
            if not pid:
                return
            ctx = event_data.get("clinical_context") or {}
            comorbidities = ctx.get("comorbidities") or {}
            cci = float(sum(1 for v in comorbidities.values() if v))
            self._static[pid] = StaticFeatures(
                age=patient.get("age"),
                gender=patient.get("gender"),
                charlson_comorbidity_index=cci if cci > 0 else None,
            )
            prov = event_data.get("provenance") or {}
            self._provenance[pid] = {
                "data_class": prov.get("data_class"),
                "plugin_id": prov.get("plugin_id"),
            }
        except Exception as exc:
            logger.debug("World Model bridge admission skipped: %s", exc)

    def on_vitals(self, event_data: dict) -> None:
        if not self.service or not self.service.is_available:
            return
        try:
            pid = str((event_data.get("patient") or {}).get("subject_id", ""))
            event_time = event_data.get("event_time")
            if not pid or not event_time:
                return

            ce = event_data.get("chartevent") or {}
            value = ce.get("value_numeric")
            if value is None:
                return

            field_key = VITAL_BY_ITEMID.get(ce.get("itemid"))
            if not field_key:
                label = (ce.get("label") or "").lower().strip()
                field_key = VITAL_BY_LABEL.get(label)
            if not field_key:
                return

            if field_key == "temperature_f":
                field_key = "temperature"
                value = _fahrenheit_to_celsius(float(value))
            elif field_key == "temperature":
                unit = (ce.get("unit") or "").lower()
                label = (ce.get("label") or "").lower()
                if "fahrenheit" in label or "°f" in unit or unit == "f":
                    value = _fahrenheit_to_celsius(float(value))

            self._merge(pid, event_time, event_data, {field_key: float(value)})
        except Exception as exc:
            logger.debug("World Model bridge vitals skipped: %s", exc)

    def on_lab(self, event_data: dict) -> None:
        if not self.service or not self.service.is_available:
            return
        try:
            pid = str((event_data.get("patient") or {}).get("subject_id", ""))
            event_time = event_data.get("event_time")
            lab = event_data.get("lab") or {}
            test = (lab.get("test_name") or "").lower().strip()
            value = lab.get("value_numeric")
            if not pid or not event_time or value is None:
                return

            field_key = LAB_BY_TEST.get(test)
            if not field_key:
                return

            self._merge(pid, event_time, event_data, {field_key: float(value)})
        except Exception as exc:
            logger.debug("World Model bridge lab skipped: %s", exc)

    def _merge(
        self,
        patient_id: str,
        event_time: str,
        event_data: dict,
        values: Dict[str, float],
    ) -> None:
        key = (patient_id, event_time)
        bucket = self._buckets.get(key)
        if bucket is None:
            self._flush_patient_buckets_except(patient_id, event_time)
            bucket = _ObservationBucket(timestamp=_parse_event_time(event_time))
            self._buckets[key] = bucket

        bucket.fields.update(values)
        prov = event_data.get("provenance") or {}
        if prov:
            bucket.provenance.update(
                {k: prov.get(k) for k in ("data_class", "plugin_id") if prov.get(k)}
            )
        if patient_id in self._provenance:
            bucket.provenance.setdefault(
                "data_class", self._provenance[patient_id].get("data_class")
            )

    def _flush_patient_buckets_except(self, patient_id: str, keep_event_time: str) -> None:
        for key in list(self._buckets.keys()):
            if key[0] == patient_id and key[1] != keep_event_time:
                self._flush_key(key)

    def _flush_key(self, key: Tuple[str, str]) -> None:
        if key in self._pushed:
            self._buckets.pop(key, None)
            return
        bucket = self._buckets.pop(key, None)
        if not bucket or not bucket.fields:
            return

        patient_id, _ = key
        obs = ClinicalObservation(timestamp=bucket.timestamp, **bucket.fields)
        static = self._static.get(patient_id)
        try:
            self.service.push_observation(
                patient_id,
                obs,
                static_features=static,
                data_class=bucket.provenance.get("data_class"),
            )
            self._pushed.add(key)

            # Fire-and-forget background simulation if a broadcast callback is set
            if self._broadcast_callback is not None:
                self._schedule_background_simulation(
                    patient_id, obs, static, dict(bucket.provenance)
                )

        except Exception as exc:
            logger.warning(
                "World Model push_observation failed for %s: %s", patient_id, exc
            )

    def _schedule_background_simulation(
        self,
        patient_id: str,
        latest_obs: ClinicalObservation,
        static: Optional[StaticFeatures],
        provenance: Dict[str, Any],
    ) -> None:
        """Schedule a background simulation on the running event loop."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            return
        if not loop.is_running():
            return
        loop.create_task(
            self._run_and_broadcast(patient_id, static, provenance)
        )

    async def _run_and_broadcast(
        self,
        patient_id: str,
        static: Optional[StaticFeatures],
        provenance: Dict[str, Any],
    ) -> None:
        """
        Run a baseline simulation from current patient state and push to SSE.

        Uses the service's internal state store so we do not need to
        re-serialize every historical observation.
        """
        from ml.world_model.schemas import InterventionScenario, SimulationRequest

        try:
            # Need at least one observation in state before simulating
            state = self.service._state_store.get(patient_id)
            if state is None or state.observation_count == 0:
                return

            # Build observation history from stored ClinicalObservation objects
            # (service.push_observation caches the raw obs on PatientStateEntry)
            obs_history = []
            for entry in state.history:
                raw_obs = getattr(entry, "raw_obs", None)
                if raw_obs is not None:
                    obs_history.append(raw_obs)

            if not obs_history:
                # State store entries don't expose raw obs — skip gracefully.
                # The frontend can still trigger manual simulations.
                return

            request = SimulationRequest(
                patient_id=patient_id,
                static_features=static or StaticFeatures(),
                observation_history=obs_history,
                scenarios=[
                    InterventionScenario(
                        name="baseline", vasopressor_level=0, iv_fluid_level=0
                    ),
                ],
                horizon_steps=6,
            )
            result = await self.service.run_simulation(request)

            payload = {
                "type": "world_model_update",
                "patient_id": patient_id,
                "simulation_id": result.simulation_id,
                "data_class": provenance.get("data_class"),
                "simulation": result.model_dump(mode="json"),
            }
            await self._broadcast_callback(payload)

        except Exception as exc:
            logger.debug(
                "World Model background simulation skipped for %s: %s", patient_id, exc
            )

    @staticmethod
    def _count_populated(fields: Dict[str, float]) -> int:
        return len(fields)
