"""
Unified Kafka Consumer for All Topics

Single consumer that handles all 4 topics to avoid DNS overload
from multiple simultaneous connections.
"""

import asyncio
import json
import logging
import os
import time
from collections import deque
from typing import List, Set, Dict
from confluent_kafka import Consumer, KafkaError, KafkaException, TopicPartition
from .config import Settings
from .models import AdmissionEvent, LabEvent, ICUAdmissionEvent, CharteventEvent, SepsisAlert, ClinicalRecommendation
from ml.streaming.ml_prediction_module import MLPredictionModule
from ml.streaming.rag_module import RAGModule

logger = logging.getLogger(__name__)


class UnifiedConsumer:
    """
    Single Kafka consumer for all topics with SSE broadcast capability

    Subscribes to all 4 topics with one connection to avoid DNS overload.
    """

    def __init__(self, settings: Settings):
        self.settings = settings

        kafka_config_dict = self._load_kafka_config_dict()

        # Kafka consumer configuration (PLAINTEXT-safe via adapters.kafka_config)
        try:
            from adapters.kafka_config import build_consumer_conf, load_kafka_settings

            kafka_settings = load_kafka_settings()
            self.consumer_config = build_consumer_conf(
                kafka_settings, "sepsense-unified-consumer-v1"
            )
            kafka_config_dict = kafka_settings
        except FileNotFoundError:
            self.consumer_config = {
                "bootstrap.servers": settings.kafka_bootstrap_servers,
                "security.protocol": settings.kafka_security_protocol,
                "sasl.mechanism": settings.kafka_sasl_mechanism,
                "sasl.username": settings.kafka_sasl_username,
                "sasl.password": settings.kafka_sasl_password,
                "group.id": "sepsense-unified-consumer-v1",
                "auto.offset.reset": "earliest",
                "enable.auto.commit": True,
                "log_level": 4,
            }

        self._kafka_settings = kafka_config_dict

        # All topics we consume from (including sepsis-alerts from ML module)
        self.topics = [
            settings.kafka_topic,  # hospital-admissions
            'patient-labs',
            'icu-admissions',
            'patient-vitals',
            'sepsis-alerts',  # ML prediction alerts
            'clinical-recommendations',  # RAG-generated recommendations
        ]

        self.consumer = None
        self.running = False

        # Circular buffers for each type
        self.recent_admissions: deque = deque(maxlen=settings.max_recent_admissions)
        self.recent_labs: deque = deque(maxlen=200)
        self.recent_icu_admissions: deque = deque(maxlen=100)
        self.recent_chartevents: deque = deque(maxlen=500)
        self.recent_sepsis_alerts: deque = deque(maxlen=100)
        self.recent_recommendations: deque = deque(maxlen=100)

        # SSE queues for each type
        self.admission_sse_queues: Set[asyncio.Queue] = set()
        self.lab_sse_queues: Set[asyncio.Queue] = set()
        self.icu_sse_queues: Set[asyncio.Queue] = set()
        self.vitals_sse_queues: Set[asyncio.Queue] = set()
        self.sepsis_sse_queues: Set[asyncio.Queue] = set()
        self.recommendation_sse_queues: Set[asyncio.Queue] = set()
        self.world_model_sse_queues: Set[asyncio.Queue] = set()
        self.copilot_sse_queues: Set[asyncio.Queue] = set()

        # Initialize ML prediction module (optional - won't break if it fails)
        self.ml_module = None
        try:
            from adapters.kafka_config import build_producer_conf, clean_bootstrap_servers

            if isinstance(self._kafka_settings, dict) and self._kafka_settings.get("bootstrap_servers"):
                producer_conf = build_producer_conf(
                    self._kafka_settings, client_id="ml-prediction-producer"
                )
                kafka_config = {
                    "bootstrap.servers": producer_conf["bootstrap.servers"],
                    "security.protocol": producer_conf["security.protocol"],
                    "log_level": 0,
                }
                for key in ("sasl.mechanism", "sasl.username", "sasl.password"):
                    if key in producer_conf:
                        kafka_config[key] = producer_conf[key]
            else:
                kafka_config = {
                    "bootstrap.servers": clean_bootstrap_servers(
                        settings.kafka_bootstrap_servers
                    ),
                    "security.protocol": settings.kafka_security_protocol,
                    "sasl.mechanism": settings.kafka_sasl_mechanism,
                    "sasl.username": settings.kafka_sasl_username,
                    "sasl.password": settings.kafka_sasl_password,
                    "log_level": 0,
                }
            self.ml_module = MLPredictionModule(
                kafka_config=kafka_config,
                model_dir="ml/models/local",
                db_path="_data/mimic_demo.db",
                tick_interval=3,  # Predict every 3 ticks
                tick_duration_minutes=15,  # Match synthetic/MIMIC producer tick_minutes
            )
            logger.info("✅ UnifiedConsumer initialized with ML prediction module")
        except Exception as e:
            logger.warning(f"⚠️  ML module initialization failed: {e}. Continuing without ML predictions.")
            logger.info("UnifiedConsumer initialized WITHOUT ML prediction module")

        self.world_model_bridge = None
        self.copilot_bridge = None

        # Initialize RAG module (optional - won't break if it fails)
        self.rag_module = None
        from rag.config import rag_generation_config_ready

        if settings.rag_enabled and rag_generation_config_ready():
            try:
                from rag.config import load_rag_config

                rag_cfg = load_rag_config()
                self.rag_module = RAGModule(
                    kafka_config=kafka_config,
                    gemini_api_key=settings.gemini_api_key,
                    rag_config=rag_cfg,
                    probability_threshold=settings.rag_probability_threshold,
                    chroma_persist_directory=settings.chroma_persist_directory,
                    chroma_collection_name=settings.chroma_collection_name,
                    embedding_model=settings.embedding_model,
                    embedding_dimension=settings.embedding_dimension,
                    generation_model=settings.generation_model,
                    retrieval_top_k=settings.retrieval_top_k,
                    retrieval_score_threshold=settings.retrieval_score_threshold,
                )
                logger.info("✅ UnifiedConsumer initialized with RAG module")
            except Exception as e:
                logger.warning(f"⚠️  RAG module initialization failed: {e}. Continuing without RAG recommendations.")
        else:
            logger.info(
                "RAG module disabled (set rag_enabled and GROQ_API_KEY or GEMINI_API_KEY)"
            )

    @staticmethod
    def _load_kafka_config_dict():
        return {}

    @staticmethod
    def _kafka_live_only_enabled() -> bool:
        flag = os.environ.get("SEPSENSE_KAFKA_LIVE_ONLY", "").strip().lower()
        return flag in ("1", "true", "yes")

    def _kafka_on_assign(self, consumer, partitions):
        """Rebalance hook: jump to topic tail when live-only (avoids hours of backlog)."""
        if self._kafka_live_only_enabled() and partitions:
            for tp in partitions:
                try:
                    low, high = consumer.get_watermark_offsets(tp, timeout=5.0)
                    tp.offset = high
                    logger.info(
                        "Kafka live-only: assign %s[%s] at end offset %s (~%s msgs behind low)",
                        tp.topic,
                        tp.partition,
                        high,
                        max(0, high - low),
                    )
                except Exception as exc:
                    logger.warning("Kafka live-only: watermark for %s failed: %s", tp, exc)
        consumer.assign(partitions)

    @staticmethod
    def _kafka_on_revoke(_consumer, _partitions):
        pass

    async def start(self):
        """Start the Kafka consumer"""
        try:
            self.consumer = Consumer(self.consumer_config)
            self.consumer.subscribe(
                self.topics,
                on_assign=self._kafka_on_assign,
                on_revoke=self._kafka_on_revoke,
            )
            self.running = True

            logger.info(f"Unified Kafka consumer started. Topics: {self.topics}")

            await self._consume_loop()

        except KafkaException as e:
            logger.error(f"Kafka error in unified consumer: {e}")
            raise

    async def _consume_loop(self):
        """Main consumption loop"""
        logger.info("Starting unified Kafka consumption loop")
        if self._kafka_live_only_enabled():
            logger.info("Kafka live-only: enabled (tail on partition assign)")

        while self.running:
            try:
                msg = await asyncio.to_thread(self.consumer.poll, timeout=1.0)

                if msg is None:
                    continue

                if msg.error():
                    if msg.error().code() == KafkaError._PARTITION_EOF:
                        logger.debug(f"Reached end of partition {msg.partition()}")
                    elif msg.error().code() == KafkaError._RESOLVE:
                        logger.debug(f"Kafka DNS resolution error: {msg.error()}")
                    else:
                        logger.error(f"Kafka error: {msg.error()}")
                    continue

                # Route message based on topic
                topic = msg.topic()
                await self._process_message(topic, msg)

            except Exception as e:
                logger.error(f"Error in unified consumption loop: {e}", exc_info=True)
                await asyncio.sleep(1)

    async def _process_message(self, topic: str, msg):
        """Process message and route to appropriate handler"""
        try:
            event_data = json.loads(msg.value().decode('utf-8'))

            # Skip warm-up test messages
            if event_data.get('test'):
                return

            if topic == self.topics[0]:  # hospital-admissions
                await self._handle_admission(event_data)
            elif topic == 'patient-labs':
                await self._handle_lab(event_data)
            elif topic == 'icu-admissions':
                await self._handle_icu(event_data)
            elif topic == 'patient-vitals':
                await self._handle_vitals(event_data)
            elif topic == 'sepsis-alerts':
                await self._handle_sepsis_alert(event_data)
            elif topic == 'clinical-recommendations':
                await self._handle_clinical_recommendation(event_data)

        except json.JSONDecodeError as e:
            logger.error(f"Failed to decode JSON: {e}")
        except Exception as e:
            logger.error(f"Failed to process message on {topic}: {e}", exc_info=True)

    async def _handle_admission(self, event_data: dict):
        """Handle admission event"""
        admission = AdmissionEvent(**event_data)
        self.recent_admissions.append(admission)

        if admission.is_high_priority:
            logger.info(f"🚨 High-priority admission: {admission.admission.type} - Patient {admission.patient.subject_id}")
        else:
            logger.debug(f"📋 Admission: {admission.admission.type} - Patient {admission.patient.subject_id}")

        await self._broadcast(admission.model_dump(), self.admission_sse_queues)

        if self.ml_module:
            asyncio.create_task(self._run_ml_admission(event_data))
        if self.world_model_bridge:
            try:
                self.world_model_bridge.on_admission(event_data)
            except Exception as wm_exc:
                logger.debug("World Model bridge admission error: %s", wm_exc)
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_admission(event_data)
            except Exception as cp_exc:
                logger.debug("Copilot bridge admission error: %s", cp_exc)

    async def _handle_lab(self, event_data: dict):
        """Handle lab event"""
        lab = LabEvent(**event_data)
        self.recent_labs.append(lab)

        if lab.is_abnormal:
            logger.info(f"🔬 Abnormal lab: {lab.lab.test_name} = {lab.lab.value_numeric} {lab.lab.unit} - Patient {lab.patient.subject_id}")
        else:
            logger.debug(f"🧪 Lab: {lab.lab.test_name} - Patient {lab.patient.subject_id}")

        await self._broadcast(lab.model_dump(), self.lab_sse_queues)

        if self.ml_module:
            asyncio.create_task(self._run_ml_lab(event_data))
        if self.world_model_bridge:
            try:
                self.world_model_bridge.on_lab(event_data)
            except Exception as wm_exc:
                logger.debug("World Model bridge lab error: %s", wm_exc)
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_lab(event_data)
            except Exception as cp_exc:
                logger.debug("Copilot bridge lab error: %s", cp_exc)

    async def _handle_icu(self, event_data: dict):
        """Handle ICU admission event"""
        icu = ICUAdmissionEvent(**event_data)
        self.recent_icu_admissions.append(icu)

        logger.info(f"🏥 ICU admission: {icu.icu_stay.first_careunit} - Patient {icu.patient.subject_id}")

        await self._broadcast(icu.model_dump(), self.icu_sse_queues)

        if self.ml_module:
            asyncio.create_task(self._run_ml_icu(event_data))
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_icu(event_data)
            except Exception as cp_exc:
                logger.debug("Copilot bridge ICU error: %s", cp_exc)

    async def _run_ml_admission(self, event_data: dict) -> None:
        if not self.ml_module:
            return
        try:
            await self.ml_module.on_admission(event_data)
        except Exception as exc:
            logger.error("ML on_admission failed: %s", exc, exc_info=True)

    async def _run_ml_lab(self, event_data: dict) -> None:
        if not self.ml_module:
            return
        try:
            await self.ml_module.on_lab(event_data)
        except Exception as exc:
            logger.error("ML on_lab failed: %s", exc, exc_info=True)

    async def _run_ml_icu(self, event_data: dict) -> None:
        if not self.ml_module:
            return
        try:
            await self.ml_module.on_icu(event_data)
        except Exception as exc:
            logger.error("ML on_icu failed: %s", exc, exc_info=True)

    async def _run_ml_vitals(self, event_data: dict) -> None:
        if not self.ml_module:
            return
        try:
            await self.ml_module.on_vitals(event_data)
        except Exception as exc:
            logger.error("ML on_vitals failed: %s", exc, exc_info=True)

    async def _handle_vitals(self, event_data: dict):
        """Handle vitals/chartevent"""
        chartevent = CharteventEvent(**event_data)
        self.recent_chartevents.append(chartevent)

        logger.debug(f"📊 Chartevent: {chartevent.chartevent.label} - Patient {chartevent.patient.subject_id}")

        await self._broadcast(chartevent.model_dump(), self.vitals_sse_queues)
        if os.environ.get("SEPSENSE_STREAM_TRACE", "").strip().lower() in ("1", "true", "yes"):
            logger.info(
                "STREAM vitals broadcast subject=%s time=%s itemid=%s value=%s class=%s",
                chartevent.patient.subject_id,
                chartevent.event_time,
                chartevent.chartevent.itemid,
                chartevent.chartevent.value_numeric,
                (event_data.get("provenance") or {}).get("data_class"),
            )

        if self.ml_module:
            asyncio.create_task(self._run_ml_vitals(event_data))
        if self.world_model_bridge:
            try:
                self.world_model_bridge.on_vitals(event_data)
            except Exception as wm_exc:
                logger.debug("World Model bridge vitals error: %s", wm_exc)
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_vitals(event_data)
            except Exception as cp_exc:
                logger.debug("Copilot bridge vitals error: %s", cp_exc)

    def attach_world_model_bridge(self, bridge) -> None:
        """Attach live-event bridge (isolated from Kafka/SSE on failure)."""
        self.world_model_bridge = bridge

    def attach_copilot_bridge(self, bridge) -> None:
        """Attach patient-aware Clinical Copilot bridge."""
        self.copilot_bridge = bridge

    async def _handle_sepsis_alert(self, event_data: dict):
        """Handle sepsis alert event from ML module"""
        alert = SepsisAlert(**event_data)
        for existing in self.recent_sepsis_alerts:
            if (
                existing.patient.subject_id == alert.patient.subject_id
                and existing.event_time == alert.event_time
            ):
                return
        self.recent_sepsis_alerts.append(alert)

        if alert.is_critical:
            logger.warning(f"🚨 CRITICAL sepsis alert: {alert.patient.subject_id} - {alert.prediction.sepsis_probability:.2%}")
        else:
            logger.info(f"⚠️  Sepsis alert: {alert.patient.subject_id} - {alert.prediction.sepsis_probability:.2%}")

        await self._broadcast(alert.model_dump(), self.sepsis_sse_queues)

        if self.rag_module:
            asyncio.create_task(self._run_rag_on_alert(event_data))
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_sepsis_alert(event_data)
            except Exception as cp_exc:
                logger.debug("Copilot bridge sepsis alert error: %s", cp_exc)

    async def _run_rag_on_alert(self, event_data: dict) -> None:
        if not self.rag_module:
            return
        try:
            await self.rag_module.on_sepsis_alert(event_data)
        except Exception as exc:
            logger.error("RAG on_sepsis_alert failed: %s", exc, exc_info=True)

    async def _handle_clinical_recommendation(self, event_data: dict):
        """Handle clinical recommendation event from RAG module"""
        recommendation = ClinicalRecommendation(**event_data)
        self.recent_recommendations.append(recommendation)

        logger.info(f"💊 Clinical recommendation generated for {recommendation.sepsis_alert.subject_id} ({len(recommendation.immediate_actions)} actions)")

        await self._broadcast(recommendation.model_dump(), self.recommendation_sse_queues)

    async def _broadcast(self, event_dict: dict, queues: Set[asyncio.Queue]):
        """Broadcast event to SSE clients"""
        if not queues:
            return

        dead_queues = set()
        for queue in queues:
            try:
                queue.put_nowait(event_dict)
            except asyncio.QueueFull:
                logger.warning("SSE queue full, dropping event")
            except Exception as e:
                logger.error(f"Failed to broadcast: {e}")
                dead_queues.add(queue)

        queues -= dead_queues

    # Subscription methods for SSE
    def subscribe_admissions(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.admission_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to admissions. Total: {len(self.admission_sse_queues)}")
        return queue

    def unsubscribe_admissions(self, queue: asyncio.Queue):
        self.admission_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from admissions. Total: {len(self.admission_sse_queues)}")

    def subscribe_labs(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.lab_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to labs. Total: {len(self.lab_sse_queues)}")
        return queue

    def unsubscribe_labs(self, queue: asyncio.Queue):
        self.lab_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from labs. Total: {len(self.lab_sse_queues)}")

    def subscribe_icu(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.icu_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to ICU. Total: {len(self.icu_sse_queues)}")
        return queue

    def unsubscribe_icu(self, queue: asyncio.Queue):
        self.icu_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from ICU. Total: {len(self.icu_sse_queues)}")

    def subscribe_vitals(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.vitals_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to vitals. Total: {len(self.vitals_sse_queues)}")
        return queue

    def unsubscribe_vitals(self, queue: asyncio.Queue):
        self.vitals_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from vitals. Total: {len(self.vitals_sse_queues)}")

    def subscribe_sepsis_alerts(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.sepsis_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to sepsis alerts. Total: {len(self.sepsis_sse_queues)}")
        return queue

    def unsubscribe_sepsis_alerts(self, queue: asyncio.Queue):
        self.sepsis_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from sepsis alerts. Total: {len(self.sepsis_sse_queues)}")

    def subscribe_recommendations(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.recommendation_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to recommendations. Total: {len(self.recommendation_sse_queues)}")
        return queue

    def unsubscribe_recommendations(self, queue: asyncio.Queue):
        self.recommendation_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from recommendations. Total: {len(self.recommendation_sse_queues)}")

    def subscribe_world_model(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=50)
        self.world_model_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to world model. Total: {len(self.world_model_sse_queues)}")
        return queue

    def unsubscribe_world_model(self, queue: asyncio.Queue):
        self.world_model_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from world model. Total: {len(self.world_model_sse_queues)}")

    def subscribe_copilot(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=50)
        self.copilot_sse_queues.add(queue)
        logger.info(f"SSE client subscribed to clinical copilot. Total: {len(self.copilot_sse_queues)}")
        return queue

    def unsubscribe_copilot(self, queue: asyncio.Queue):
        self.copilot_sse_queues.discard(queue)
        logger.info(f"SSE client unsubscribed from clinical copilot. Total: {len(self.copilot_sse_queues)}")

    async def broadcast_world_model_update(self, event_dict: dict):
        """Broadcast a world model prediction update to SSE clients."""
        await self._broadcast(event_dict, self.world_model_sse_queues)
        if self.copilot_bridge:
            try:
                self.copilot_bridge.on_world_model_update(event_dict)
            except Exception as cp_exc:
                logger.debug("Copilot bridge world model error: %s", cp_exc)

    async def broadcast_copilot_update(self, event_dict: dict):
        """Broadcast a Clinical Copilot assessment update to SSE clients."""
        await self._broadcast(event_dict, self.copilot_sse_queues)

    # Getter methods for recent data
    def get_recent_admissions(self) -> List[dict]:
        return [a.model_dump() for a in reversed(self.recent_admissions)]

    def get_recent_labs(self) -> List[dict]:
        return [l.model_dump() for l in reversed(self.recent_labs)]

    def get_recent_icu_admissions(self) -> List[dict]:
        return [i.model_dump() for i in reversed(self.recent_icu_admissions)]

    def get_recent_chartevents(self) -> List[dict]:
        return [c.model_dump() for c in reversed(self.recent_chartevents)]

    def get_recent_sepsis_alerts(self) -> List[dict]:
        return [s.model_dump() for s in reversed(self.recent_sepsis_alerts)]

    def get_recent_recommendations(self) -> List[dict]:
        return [r.model_dump() for r in reversed(self.recent_recommendations)]

    async def stop(self):
        """Stop the consumer"""
        logger.info("Stopping unified Kafka consumer...")
        self.running = False

        # Flush ML module
        if self.ml_module:
            self.ml_module.flush()

        # Flush RAG module
        if self.rag_module:
            self.rag_module.flush()

        # Stop Copilot bridge
        if self.copilot_bridge:
            self.copilot_bridge.stop()

        if self.consumer:
            await asyncio.to_thread(self.consumer.close)

        # Clear all queues
        self.admission_sse_queues.clear()
        self.lab_sse_queues.clear()
        self.icu_sse_queues.clear()
        self.vitals_sse_queues.clear()
        self.sepsis_sse_queues.clear()
        self.recommendation_sse_queues.clear()
        self.world_model_sse_queues.clear()
        self.copilot_sse_queues.clear()

        logger.info("Unified Kafka consumer stopped")
