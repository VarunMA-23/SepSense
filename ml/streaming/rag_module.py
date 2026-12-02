"""
RAG Module - Pluggable clinical recommendation engine for UnifiedConsumer

Does NOT consume Kafka directly - receives sepsis alerts via callback from UnifiedConsumer.
Generates evidence-based recommendations using local ChromaDB + Gemini RAG.
Publishes to clinical-recommendations topic.
"""

import json
import logging
import time
import uuid
from datetime import datetime
from typing import Dict, List, Optional
from confluent_kafka import Producer
from rag.embedding_service import create_embedding_service
from rag.llm_generation import LLMGenerationClient
from rag.vector_store import ChromaGuidelineStore
from backend.api.models import (
    ClinicalRecommendation,
    SepsisAlertReference,
    RecommendationAction,
    MonitoringProtocol,
    EvidenceSource,
)

logger = logging.getLogger(__name__)


class RAGModule:
    """
    RAG module that plugs into UnifiedConsumer

    Architecture:
    - UnifiedConsumer calls on_sepsis_alert() for each sepsis alert
    - Filters by probability threshold (default: 0.5 = HIGH/CRITICAL only)
    - Queries local ChromaDB for relevant guidelines
    - Generates recommendations using Gemini
    - Publishes to clinical-recommendations topic via its own Producer
    """

    def __init__(
        self,
        kafka_config: dict,
        gemini_api_key: str = "",
        rag_config: Optional[dict] = None,
        probability_threshold: float = 0.5,
        chroma_persist_directory: str = "_data/chroma_db",
        chroma_collection_name: str = "sepsis_guidelines_minilm",
        embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2",
        embedding_dimension: int = 384,
        generation_model: str = "gemini-3.1-flash-lite",
        retrieval_top_k: int = 5,
        retrieval_score_threshold: float = 0.7,
    ):
        logger.info("Initializing RAGModule...")

        self.probability_threshold = probability_threshold
        self.retrieval_top_k = retrieval_top_k
        self.retrieval_score_threshold = retrieval_score_threshold
        self._published_alert_keys: Dict[str, str] = {}

        try:
            self.vector_store = ChromaGuidelineStore(
                persist_directory=chroma_persist_directory,
                collection_name=chroma_collection_name,
                embedding_model=embedding_model,
                embedding_dimension=embedding_dimension,
            )
            doc_count = self.vector_store.count_documents()
            logger.info(
                "ChromaDB guideline store ready (%s chunks at %s)",
                doc_count,
                chroma_persist_directory,
            )
        except Exception as e:
            logger.error("Failed to open ChromaDB: %s", e)
            raise

        try:
            self.embedding_service = create_embedding_service(
                {
                    "embedding_provider": "local",
                    "embedding_model": embedding_model,
                }
            )
            logger.info(
                "Initialized local embedding service (%s; loads on first query)",
                embedding_model,
            )
        except Exception as e:
            logger.error("Failed to initialize local embeddings: %s", e)
            raise

        try:
            gen_cfg = dict(rag_config or {})
            if gemini_api_key and not gen_cfg.get("gemini_api_key"):
                if str(gemini_api_key).startswith("gsk_"):
                    gen_cfg.setdefault("groq_api_key", gemini_api_key)
                    gen_cfg.setdefault("generation_provider", "groq")
                else:
                    gen_cfg.setdefault("gemini_api_key", gemini_api_key)
            gen_cfg.setdefault("generation_model", generation_model)
            self.llm_client = LLMGenerationClient.from_config(gen_cfg)
            if not self.llm_client.is_ready:
                raise RuntimeError("LLM generation client not configured")
            self.generation_model = self.llm_client.model
            logger.info(
                "Initialized RAG generation (%s): %s",
                self.llm_client.provider,
                self.generation_model,
            )
        except Exception as e:
            logger.error(f"Failed to initialize LLM generation client: {e}")
            raise

        # Kafka producer for clinical-recommendations
        self.producer = Producer(kafka_config)
        self.recommendation_topic = "clinical-recommendations"
        logger.info(f"RAGModule ready (threshold: {probability_threshold})")

    async def on_sepsis_alert(self, event_data: dict):
        """
        Callback from UnifiedConsumer when sepsis alert is received

        Args:
            event_data: Sepsis alert event dictionary
        """
        try:
            # Extract alert details
            patient = event_data.get("patient", {})
            admission = event_data.get("admission", {})
            prediction = event_data.get("prediction", {})

            subject_id = patient.get("subject_id", "unknown")
            patient_age = patient.get("age")  # Get patient age
            hadm_id = admission.get("hadm_id")
            probability = prediction.get("sepsis_probability", 0.0)
            risk_level = prediction.get("risk_level", "UNKNOWN")
            event_time = event_data.get("event_time", datetime.utcnow().isoformat())

            # Filter by threshold
            if probability < self.probability_threshold:
                logger.debug(f"Skipping alert for {subject_id} (probability {probability:.2f} < {self.probability_threshold})")
                return

            dedupe_key = f"{subject_id}:{hadm_id}:{event_time}:{probability:.4f}"
            if self._published_alert_keys.get(dedupe_key):
                logger.debug("Skipping duplicate RAG trigger for %s", dedupe_key)
                return

            # Determine patient category from age
            patient_category = self._determine_patient_category(patient_age)
            logger.info(f"Generating recommendation for {subject_id} (age: {patient_age}, category: {patient_category}, probability: {probability:.2f}, risk: {risk_level})")

            # Generate recommendation
            start_time = time.time()
            recommendation = await self._generate_recommendation(
                subject_id=subject_id,
                hadm_id=hadm_id,
                probability=probability,
                risk_level=risk_level,
                alert_time=event_time,
                sofa_score=prediction.get("sofa_score", 0.0),
                patient_age=patient_age,
                patient_category=patient_category
            )
            generation_time_ms = int((time.time() - start_time) * 1000)

            # Publish to Kafka
            self._publish_recommendation(recommendation, generation_time_ms)
            self._published_alert_keys[dedupe_key] = recommendation.recommendation_id

        except Exception as e:
            logger.error(f"Error processing sepsis alert: {e}", exc_info=True)

    def _determine_patient_category(self, age: Optional[int]) -> Optional[str]:
        """
        Determine patient category from age

        Args:
            age: Patient age in years

        Returns:
            "adult", "pediatric", or None if age unknown
        """
        if age is None:
            logger.warning("Patient age unknown, will search all categories")
            return None

        # Standard cutoff: pediatric = under 18 years
        if age < 18:
            return "pediatric"
        else:
            return "adult"

    async def _generate_recommendation(
        self,
        subject_id: str,
        hadm_id: Optional[str],
        probability: float,
        risk_level: str,
        alert_time: str,
        sofa_score: float,
        patient_age: Optional[int],
        patient_category: Optional[str]
    ) -> ClinicalRecommendation:
        """
        Generate clinical recommendation using RAG

        Args:
            subject_id: Patient ID
            hadm_id: Admission ID
            probability: Sepsis probability
            risk_level: Risk level (LOW/MEDIUM/HIGH/CRITICAL)
            alert_time: Alert timestamp
            sofa_score: SOFA score

        Returns:
            ClinicalRecommendation model
        """
        # Build query context
        query_text = self._build_query(probability, risk_level, sofa_score)

        # Get query embedding
        query_embedding = await self.embedding_service.embed_query(query_text)

        search_results = self.vector_store.vector_search(
            query_embedding=query_embedding,
            top_k=self.retrieval_top_k,
            score_threshold=self.retrieval_score_threshold,
            patient_category=patient_category,
        )

        if not search_results:
            logger.warning(f"No relevant guidelines found for {subject_id}")
            # Return minimal recommendation
            return self._create_fallback_recommendation(
                subject_id, hadm_id, probability, risk_level, alert_time
            )

        # Build Gemini prompt with retrieved context
        prompt = self._build_gemini_prompt(
            query_text=query_text,
            retrieved_docs=search_results,
            risk_level=risk_level,
            sofa_score=sofa_score
        )

        raw_text = await self.llm_client.generate(prompt)

        # Parse structured response
        recommendation = self._parse_gemini_response(
            response=raw_text,
            subject_id=subject_id,
            hadm_id=hadm_id,
            probability=probability,
            risk_level=risk_level,
            alert_time=alert_time,
            evidence_sources=search_results
        )

        return recommendation

    def _build_query(self, probability: float, risk_level: str, sofa_score: float) -> str:
        """Build search query from alert context"""
        return f"""
        Sepsis patient with {risk_level} risk (probability: {probability:.1%}, SOFA: {sofa_score:.1f}).
        What are the immediate treatment actions, monitoring protocols, and evidence-based interventions
        according to Surviving Sepsis Campaign guidelines?
        """

    def _build_gemini_prompt(
        self,
        query_text: str,
        retrieved_docs: List[Dict],
        risk_level: str,
        sofa_score: float
    ) -> str:
        """Build prompt for Gemini with retrieved context"""
        context = "\n\n".join([
            f"[Source: {doc['source_file']}, Page {doc['page_number']}, Relevance: {doc['relevance_score']:.2f}]\n{doc['text']}"
            for doc in retrieved_docs
        ])

        prompt = f"""You are a clinical decision support system for sepsis management.

PATIENT CONTEXT:
{query_text}

RELEVANT GUIDELINES:
{context}

Generate evidence-based clinical recommendations in the following JSON format:
{{
  "immediate_actions": [
    {{
      "action": "Specific action to take",
      "priority": "IMMEDIATE|URGENT|ROUTINE",
      "timing": "Timeframe (e.g., 'Within 1 hour')",
      "rationale": "Clinical reasoning"
    }}
  ],
  "monitoring": {{
    "vital_signs": ["List of vital signs to monitor"],
    "laboratory_tests": ["List of labs to order"],
    "frequency": "Monitoring frequency"
  }},
  "clinical_rationale": "Brief explanation of the overall approach"
}}

Focus on:
1. Hour-1 Bundle for sepsis (blood cultures, antibiotics, lactate, fluids)
2. Monitoring protocols appropriate for risk level
3. Evidence-based interventions from the guidelines
4. Practical, actionable steps for clinicians

Return ONLY valid JSON, no additional text."""

        return prompt

    def _parse_gemini_response(
        self,
        response,
        subject_id: str,
        hadm_id: Optional[str],
        probability: float,
        risk_level: str,
        alert_time: str,
        evidence_sources: List[Dict]
    ) -> ClinicalRecommendation:
        """Parse LLM JSON response into ClinicalRecommendation model"""
        try:
            if isinstance(response, str):
                response_text = response.strip()
            else:
                response_text = (getattr(response, "text", None) or "").strip()
            if response_text.startswith("```json"):
                response_text = response_text.split("```json")[1].split("```")[0].strip()
            elif response_text.startswith("```"):
                response_text = response_text.split("```")[1].split("```")[0].strip()

            data = json.loads(response_text)

            # Build recommendation
            return ClinicalRecommendation(
                event_time=datetime.utcnow().isoformat(),
                recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
                sepsis_alert=SepsisAlertReference(
                    subject_id=subject_id,
                    hadm_id=hadm_id,
                    sepsis_probability=probability,
                    risk_level=risk_level,
                    alert_time=alert_time
                ),
                immediate_actions=[
                    RecommendationAction(**action)
                    for action in data.get("immediate_actions", [])
                ],
                monitoring=MonitoringProtocol(**data.get("monitoring", {})),
                clinical_rationale=data.get("clinical_rationale", ""),
                evidence_sources=[
                    EvidenceSource(
                        source_file=src["source_file"],
                        page_number=src["page_number"],
                        section="Sepsis Guidelines",
                        relevance_score=src["relevance_score"]
                    )
                    for src in evidence_sources
                ],
                model_version=self.generation_model,
                generation_time_ms=0  # Will be set by caller
            )

        except Exception as e:
            logger.error(f"Failed to parse Gemini response: {e}")
            return self._create_fallback_recommendation(
                subject_id, hadm_id, probability, risk_level, alert_time
            )

    def _create_fallback_recommendation(
        self,
        subject_id: str,
        hadm_id: Optional[str],
        probability: float,
        risk_level: str,
        alert_time: str
    ) -> ClinicalRecommendation:
        """Create minimal fallback recommendation if RAG fails"""
        return ClinicalRecommendation(
            event_time=datetime.utcnow().isoformat(),
            recommendation_id=f"rec_{uuid.uuid4().hex[:8]}",
            sepsis_alert=SepsisAlertReference(
                subject_id=subject_id,
                hadm_id=hadm_id,
                sepsis_probability=probability,
                risk_level=risk_level,
                alert_time=alert_time
            ),
            immediate_actions=[
                RecommendationAction(
                    action="Obtain blood cultures before antibiotics",
                    priority="IMMEDIATE",
                    timing="Within 1 hour",
                    rationale="Standard Hour-1 Bundle"
                ),
                RecommendationAction(
                    action="Administer broad-spectrum antibiotics",
                    priority="IMMEDIATE",
                    timing="Within 1 hour",
                    rationale="Early antibiotics reduce mortality"
                )
            ],
            monitoring=MonitoringProtocol(
                vital_signs=["Blood pressure", "Heart rate", "SpO2"],
                laboratory_tests=["Lactate", "Procalcitonin"],
                frequency="Every 2 hours"
            ),
            clinical_rationale="Standard sepsis management protocol (RAG system unavailable)",
            evidence_sources=[],
            model_version="fallback",
            generation_time_ms=0
        )

    def _publish_recommendation(self, recommendation: ClinicalRecommendation, generation_time_ms: int):
        """Publish recommendation to Kafka"""
        try:
            # Update generation time
            recommendation.generation_time_ms = generation_time_ms

            # Serialize to JSON
            message = recommendation.model_dump_json()

            # Publish to Kafka
            self.producer.produce(
                topic=self.recommendation_topic,
                value=message.encode("utf-8"),
                key=recommendation.sepsis_alert.subject_id.encode("utf-8"),
                callback=self._delivery_callback
            )

            # Flush producer
            self.producer.poll(0)

            logger.info(f"Published recommendation {recommendation.recommendation_id} ({generation_time_ms}ms)")

        except Exception as e:
            logger.error(f"Failed to publish recommendation: {e}")

    def _delivery_callback(self, err, msg):
        """Kafka delivery callback"""
        if err:
            logger.error(f"Recommendation delivery failed: {err}")
        else:
            logger.debug(f"Recommendation delivered to {msg.topic()} [{msg.partition()}]")

    def flush(self):
        """Flush pending messages"""
        logger.info("Flushing RAG module producer...")
        self.producer.flush(timeout=10)

    def close(self):
        """Clean up resources"""
        logger.info("Closing RAG module...")
        self.flush()
        self.vector_store.close()
