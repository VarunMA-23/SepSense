"""Kafka publisher with stats and provenance-aware sends."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Optional

from confluent_kafka import Producer

from adapters.kafka_config import build_producer_conf, load_kafka_settings
from adapters.schema import DataClass, attach_provenance, topic_for_event, validate_canonical_event

logger = logging.getLogger(__name__)


class KafkaEventPublisher:
    def __init__(
        self,
        *,
        client_id: str = "sepsense-adapter-publisher",
        config_path: str = "_data/kafka_config.json",
        event_hook: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    ):
        self._config_path = config_path
        self._event_hook = event_hook
        self._producer: Optional[Producer] = None
        self._connected = False
        self._last_error: Optional[str] = None
        self._published_total = 0
        self._published_by_type: dict[str, int] = {}
        self._window_start_ts = time.time()

    @property
    def connected(self) -> bool:
        return self._connected and self._producer is not None

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    def connect(self) -> None:
        try:
            settings = load_kafka_settings(self._config_path)
            conf = build_producer_conf(settings, client_id="sepsense-adapter-publisher")
            self._producer = Producer(conf)
            self._connected = True
            self._last_error = None
            logger.info("KafkaEventPublisher connected to %s", conf["bootstrap.servers"])
        except Exception as exc:
            self._connected = False
            self._last_error = str(exc)
            raise

    def disconnect(self) -> None:
        if self._producer:
            try:
                self._producer.flush(5)
            except Exception:
                pass
        self._producer = None
        self._connected = False

    def publish(
        self,
        event: dict[str, Any],
        *,
        plugin_id: str,
        data_class: DataClass,
        plugin_version: str = "1.0.0",
        simulation_time: Optional[str] = None,
    ) -> str:
        if not self._producer:
            raise RuntimeError("Publisher not connected")

        validate_canonical_event(event)
        if self._event_hook:
            event = self._event_hook(event)
        enriched = attach_provenance(
            event,
            plugin_id=plugin_id,
            data_class=data_class,
            plugin_version=plugin_version,
            simulation_time=simulation_time,
        )
        topic = topic_for_event(enriched)
        key = None
        if patient := enriched.get("patient"):
            key = str(patient.get("subject_id"))

        def _cb(err, _msg):
            if err:
                self._last_error = str(err)
                logger.error("Kafka delivery failed: %s", err)

        self._producer.produce(
            topic=topic,
            key=key,
            value=json.dumps(enriched).encode("utf-8"),
            callback=_cb,
        )
        self._producer.poll(0)

        et = enriched.get("event_type", "UNKNOWN")
        self._published_total += 1
        self._published_by_type[et] = self._published_by_type.get(et, 0) + 1
        return topic

    def flush(self, timeout: float = 5.0) -> None:
        if self._producer:
            self._producer.flush(timeout)

    def stats(self) -> dict[str, Any]:
        elapsed = max(time.time() - self._window_start_ts, 0.001)
        return {
            "published_total": self._published_total,
            "published_by_type": dict(self._published_by_type),
            "events_per_second": round(self._published_total / elapsed, 3),
        }

    def reset_stats(self) -> None:
        self._published_total = 0
        self._published_by_type.clear()
        self._window_start_ts = time.time()