"""MIMIC-IV SQLite replay adapter (existing UnifiedProducer logic)."""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from adapters.base import BaseDataSourceAdapter
from adapters.publisher.kafka_event_publisher import KafkaEventPublisher
from adapters.schema import DataClass
from adapters.status import AdapterStatus, ConnectionState, RuntimeState

logger = logging.getLogger(__name__)


class MimicReplayAdapter(BaseDataSourceAdapter):
    plugin_id = "mimic-replay"
    name = "MIMIC Demo Replay"
    description = "Replays MIMIC-IV demo events from SQLite into Kafka by simulation clock window"
    data_class = DataClass.REPLAY.value
    version = "1.0.0"

    def __init__(
        self,
        db_path: str = "_data/mimic_demo.db",
        kafka_config_path: str = "_data/kafka_config.json",
    ):
        self.db_path = db_path
        self.kafka_config_path = kafka_config_path
        self._publisher: Optional[KafkaEventPublisher] = None
        self._conn: Optional[sqlite3.Connection] = None
        self._config: dict[str, Any] = {}
        self._runtime = RuntimeState.STOPPED
        self._connection = ConnectionState.DISCONNECTED
        self._last_error: Optional[str] = None
        self._tick_count = 0
        self._totals = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        self._subject_ids: list[int] = []

    def connect(self) -> None:
        path = Path(self.db_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent.parent / self.db_path
        if not path.exists():
            raise FileNotFoundError(f"MIMIC database not found: {path}")
        self.db_path = str(path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._publisher = KafkaEventPublisher(config_path=self.kafka_config_path)
        self._publisher.connect()
        self._connection = ConnectionState.CONNECTED
        self._last_error = None

    def disconnect(self) -> None:
        if self._publisher:
            self._publisher.disconnect()
        if self._conn:
            self._conn.close()
        self._conn = None
        self._publisher = None
        self._connection = ConnectionState.DISCONNECTED

    def start(self, config: dict[str, Any]) -> None:
        self._config = dict(config)
        ids = config.get("subject_ids") or []
        if not ids:
            raise ValueError("subject_ids required for MIMIC replay")
        self._subject_ids = [int(x) for x in ids]
        self._tick_count = 0
        self._totals = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        if self._publisher:
            self._publisher.reset_stats()
        self._runtime = RuntimeState.RUNNING
        self._last_error = None

    def stop(self) -> None:
        self._runtime = RuntimeState.STOPPED
        if self._publisher:
            self._publisher.flush(5)

    def configure(self, config: dict[str, Any]) -> None:
        self._config.update(config)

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
            config={k: v for k, v in self._config.items() if k != "password"},
        )

    def process_tick(
        self, window_start: str, window_end: str, simulation_time: str
    ) -> dict[str, int]:
        if self._runtime != RuntimeState.RUNNING or not self._conn or not self._publisher:
            return {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}

        counts = {"admissions": 0, "labs": 0, "icu": 0, "vitals": 0}
        try:
            for row in self._get_admissions(window_start, window_end):
                self._publisher.publish(
                    self._format_admission(row),
                    plugin_id=self.plugin_id,
                    data_class=DataClass.REPLAY,
                    plugin_version=self.version,
                    simulation_time=simulation_time,
                )
                counts["admissions"] += 1
            if counts["admissions"]:
                self._publisher.flush(5)
                time.sleep(0.05)

            for row in self._get_labs(window_start, window_end):
                self._publisher.publish(
                    self._format_lab(row),
                    plugin_id=self.plugin_id,
                    data_class=DataClass.REPLAY,
                    plugin_version=self.version,
                    simulation_time=simulation_time,
                )
                counts["labs"] += 1
            if counts["labs"]:
                self._publisher.flush(5)
                time.sleep(0.05)

            for row in self._get_icu(window_start, window_end):
                self._publisher.publish(
                    self._format_icu(row),
                    plugin_id=self.plugin_id,
                    data_class=DataClass.REPLAY,
                    plugin_version=self.version,
                    simulation_time=simulation_time,
                )
                counts["icu"] += 1
            if counts["icu"]:
                self._publisher.flush(5)
                time.sleep(0.05)

            for row in self._get_vitals(window_start, window_end):
                self._publisher.publish(
                    self._format_vitals(row),
                    plugin_id=self.plugin_id,
                    data_class=DataClass.REPLAY,
                    plugin_version=self.version,
                    simulation_time=simulation_time,
                )
                counts["vitals"] += 1
            if counts["vitals"]:
                self._publisher.flush(5)

            self._tick_count += 1
            for k, v in counts.items():
                self._totals[k] += v
        except Exception as exc:
            self._last_error = str(exc)
            self._runtime = RuntimeState.ERROR
            logger.exception("MIMIC replay tick failed")
            raise

        return counts

    def _subject_filter(self, query: str, params: list) -> tuple[str, list]:
        if not self._subject_ids:
            return query, params
        placeholders = ",".join("?" * len(self._subject_ids))
        query += f" AND subject_id IN ({placeholders})"
        params.extend(self._subject_ids)
        return query, params

    def _get_admissions(self, ws: str, we: str):
        query = """
            SELECT a.subject_id, a.hadm_id, a.admittime, a.dischtime,
                   a.admission_type, a.admission_location, a.insurance,
                   a.language, a.marital_status, a.discharge_location,
                   p.gender, p.anchor_age
            FROM admissions a
            JOIN patients p ON a.subject_id = p.subject_id
            WHERE a.admittime >= ? AND a.admittime < ?
        """
        params = [ws, we]
        query, params = self._subject_filter(query.replace("subject_id", "a.subject_id"), params)
        query += " ORDER BY a.admittime"
        return self._conn.execute(query, params).fetchall()

    def _format_admission(self, row) -> dict:
        return {
            "event_type": "ADMISSION",
            "event_time": row["admittime"],
            "processing_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "patient": {
                "subject_id": str(row["subject_id"]),
                "gender": row["gender"],
                "age": row["anchor_age"],
            },
            "admission": {
                "hadm_id": str(row["hadm_id"]),
                "type": row["admission_type"],
                "location": row["admission_location"],
                "insurance": row["insurance"],
                "language": row["language"] or "Unknown",
                "marital_status": row["marital_status"] or "Unknown",
            },
            "discharge": {
                "time": row["dischtime"],
                "location": row["discharge_location"],
            },
        }

    def _get_labs(self, ws: str, we: str):
        query = """
            SELECT l.labevent_id, l.subject_id, l.hadm_id, l.specimen_id,
                   l.charttime, l.storetime, l.itemid, l.valuenum, l.valueuom,
                   l.ref_range_lower, l.ref_range_upper, l.flag,
                   d.label as test_name, d.category
            FROM labevents l
            JOIN d_labitems d ON l.itemid = d.itemid
            WHERE l.charttime >= ? AND l.charttime < ?
        """
        params = [ws, we]
        query, params = self._subject_filter(query.replace("subject_id", "l.subject_id"), params)
        query += " ORDER BY l.charttime"
        return self._conn.execute(query, params).fetchall()

    def _format_lab(self, row) -> dict:
        return {
            "event_type": "LAB_RESULT",
            "event_time": row["charttime"],
            "store_time": row["storetime"],
            "processing_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "patient": {"subject_id": str(row["subject_id"])},
            "admission": {"hadm_id": str(row["hadm_id"]) if row["hadm_id"] else None},
            "lab": {
                "labevent_id": str(row["labevent_id"]),
                "specimen_id": str(row["specimen_id"]),
                "itemid": row["itemid"],
                "test_name": row["test_name"],
                "value_numeric": float(row["valuenum"]) if row["valuenum"] else None,
                "unit": row["valueuom"],
                "ref_range_lower": float(row["ref_range_lower"]) if row["ref_range_lower"] else None,
                "ref_range_upper": float(row["ref_range_upper"]) if row["ref_range_upper"] else None,
                "flag": row["flag"],
                "category": row["category"],
            },
        }

    def _get_icu(self, ws: str, we: str):
        query = """
            SELECT i.subject_id, i.hadm_id, i.stay_id, i.first_careunit,
                   i.last_careunit, i.intime, i.outtime, i.los
            FROM icustays i
            WHERE i.intime >= ? AND i.intime < ?
        """
        params = [ws, we]
        query, params = self._subject_filter(query.replace("subject_id", "i.subject_id"), params)
        query += " ORDER BY i.intime"
        return self._conn.execute(query, params).fetchall()

    def _format_icu(self, row) -> dict:
        return {
            "event_type": "ICU_ADMISSION",
            "event_time": row["intime"],
            "processing_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "patient": {"subject_id": str(row["subject_id"])},
            "admission": {"hadm_id": str(row["hadm_id"]) if row["hadm_id"] else None},
            "icu_stay": {
                "stay_id": str(row["stay_id"]),
                "first_careunit": row["first_careunit"] or "MICU",
                "last_careunit": row["last_careunit"] or "MICU",
                "intime": row["intime"],
                "outtime": row["outtime"],
                "los_days": float(row["los"]) if row["los"] else None,
                "status": "DISCHARGED" if row["outtime"] else "ACTIVE",
                "is_transfer": row["first_careunit"] != row["last_careunit"],
            },
        }

    def _get_vitals(self, ws: str, we: str):
        query = """
            SELECT c.subject_id, c.hadm_id, c.stay_id, c.charttime, c.storetime,
                   c.itemid, c.valuenum, c.valueuom, d.label, d.category,
                   d.unitname, d.param_type, i.first_careunit, i.last_careunit, i.los
            FROM chartevents c
            JOIN d_items d ON c.itemid = d.itemid
            LEFT JOIN icustays i ON c.stay_id = i.stay_id
            WHERE c.charttime >= ? AND c.charttime < ? AND c.warning = '0'
        """
        params = [ws, we]
        query, params = self._subject_filter(query.replace("subject_id", "c.subject_id"), params)
        query += " ORDER BY c.charttime"
        return self._conn.execute(query, params).fetchall()

    def _format_vitals(self, row) -> dict:
        return {
            "event_type": "CHARTEVENT",
            "event_time": row["charttime"],
            "store_time": row["storetime"],
            "processing_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "patient": {"subject_id": str(row["subject_id"])},
            "admission": {"hadm_id": str(row["hadm_id"]) if row["hadm_id"] else None},
            "icu_stay": {
                "stay_id": str(row["stay_id"]) if row["stay_id"] else None,
                "first_careunit": row["first_careunit"] or "MICU",
                "last_careunit": row["last_careunit"] or "MICU",
                "los_days": float(row["los"]) if row["los"] else None,
            },
            "chartevent": {
                "itemid": row["itemid"],
                "label": row["label"] or "Heart Rate",
                "category": row["category"],
                "param_type": row["param_type"],
                "value_text": None,
                "value_numeric": float(row["valuenum"]) if row["valuenum"] else None,
                "unit": row["valueuom"] or row["unitname"],
            },
        }