"""
Patient-Aware Clinical RAG Copilot & Reasoning Engine.

Extends the existing ChromaDB + local MiniLM + Gemini RAG pipeline with:
- Patient-aware clinical query construction
- Compact temporal context formatting (observations vs derived vs predictions vs simulated)
- Structured, prioritized clinical recommendations with verified guideline citations
- Patient-isolated conversational copilot with fresh context on every turn
- Stale-response protection, timeout handling, and graceful degradation
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from rag.config import (
    load_rag_config,
    rag_embedding_config_ready,
    rag_generation_config_ready,
)
from rag.context_schemas import (
    ClinicalAssessment,
    ClinicalStateSnapshot,
    CopilotChatMessage,
    CopilotChatResponse,
    CopilotStatus,
    GuidelineEvidence,
    StructuredRecommendation,
    SupportingObservation,
)
from rag.embedding_service import create_embedding_service
from rag.patient_context import PatientContextEngine
from rag.vector_store import ChromaGuidelineStore

logger = logging.getLogger(__name__)


def _strip_json_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```json"):
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif text.startswith("```"):
        text = text.split("```", 1)[1].split("```", 1)[0].strip()
    return text


def build_clinical_query(
    snapshot: ClinicalStateSnapshot,
    user_question: Optional[str] = None,
) -> str:
    """
    Construct a targeted clinical retrieval query from the patient's state
    without dumping the entire raw patient record.
    """
    parts: List[str] = []

    if snapshot.age is not None and snapshot.age < 18:
        parts.append("pediatric sepsis")
    else:
        parts.append("adult sepsis Surviving Sepsis Campaign")

    risk = snapshot.risk_trajectory
    if risk.current_risk_level in ("HIGH", "CRITICAL"):
        parts.append(f"{risk.current_risk_level.lower()} risk sepsis management hour-1 bundle")
    elif risk.current_risk_level == "MEDIUM":
        parts.append("suspected sepsis monitoring reassessment")

    if risk.trend == "increasing":
        parts.append("clinical deterioration escalating sepsis risk")

    # Map key clinical abnormalities to guideline concepts
    abn_terms: List[str] = []
    map_obs = snapshot.vitals.get("map")
    sbp_obs = snapshot.vitals.get("sbp")
    if (map_obs and map_obs.value is not None and map_obs.value < 65) or (
        sbp_obs and sbp_obs.value is not None and sbp_obs.value < 90
    ):
        abn_terms.append("hypotension septic shock fluid resuscitation vasopressors MAP 65")

    hr_obs = snapshot.vitals.get("heart_rate")
    if hr_obs and hr_obs.is_abnormal and hr_obs.value is not None and hr_obs.value > 100:
        abn_terms.append("tachycardia hemodynamic assessment")

    spo2_obs = snapshot.vitals.get("spo2")
    rr_obs = snapshot.vitals.get("resp_rate")
    if (spo2_obs and spo2_obs.is_abnormal) or (rr_obs and rr_obs.is_abnormal):
        abn_terms.append("respiratory distress hypoxemia oxygen therapy")

    lactate_obs = snapshot.labs.get("lactate")
    if lactate_obs and lactate_obs.value is not None and lactate_obs.value >= 2.0:
        abn_terms.append("elevated lactate tissue hypoperfusion lactate clearance")

    creat_obs = snapshot.labs.get("creatinine")
    if creat_obs and creat_obs.is_abnormal:
        abn_terms.append("acute kidney injury renal dysfunction")

    plat_obs = snapshot.labs.get("platelets")
    if plat_obs and plat_obs.is_abnormal:
        abn_terms.append("thrombocytopenia coagulopathy")

    if snapshot.world_model.available and snapshot.world_model.predicted_deterioration_signals:
        abn_terms.append("early deterioration monitoring")

    if abn_terms:
        parts.extend(abn_terms[:4])

    if user_question:
        parts.append(user_question.strip())

    return " | ".join(parts)


def format_patient_context_for_llm(snapshot: ClinicalStateSnapshot) -> str:
    """
    Build a compact, unambiguous clinical summary for Gemini,
    explicitly separating observed values, derived features, model predictions,
    and simulated World Model trajectories.
    """
    lines: List[str] = [
        f"PATIENT: {snapshot.patient_id}"
        + (f" | HADM: {snapshot.hadm_id}" if snapshot.hadm_id else "")
        + (f" | Age: {snapshot.age}" if snapshot.age is not None else " | Age: unknown")
        + (f" | Sex: {snapshot.gender}" if snapshot.gender else ""),
        f"DATA SOURCE: {snapshot.data_source} | Sim Status: {snapshot.simulation_status} | Sim Time: {snapshot.simulation_timestamp or 'unknown'} | Context v{snapshot.context_version}",
    ]

    if snapshot.comorbidities:
        active_comorb = [k for k, v in snapshot.comorbidities.items() if v]
        if active_comorb:
            lines.append(f"COMORBIDITIES: {', '.join(active_comorb)}")

    # Observed Vitals
    lines.append("\n[OBSERVED VITALS]")
    if snapshot.vitals:
        for v in snapshot.vitals.values():
            prev_txt = f" (prev: {v.previous_value}, trend: {v.trend}" if v.previous_value is not None else f" (trend: {v.trend}"
            flags = []
            if v.is_abnormal:
                flags.append(f"ABNORMAL: {v.abnormality_reason or 'out of range'}")
            if v.is_sudden_change:
                flags.append("SUDDEN CHANGE")
            if v.is_persistent_abnormality:
                flags.append("PERSISTENT")
            if v.is_outdated:
                flags.append("OUTDATED")
            flag_txt = f" [{', '.join(flags)}]" if flags else ""
            lines.append(
                f"- {v.label}: {v.value} {v.unit or ''}{prev_txt}){flag_txt} @ {v.timestamp}"
            )
    else:
        lines.append("- None observed yet.")

    # Observed Labs
    lines.append("\n[OBSERVED LABS]")
    if snapshot.labs:
        for lb in snapshot.labs.values():
            prev_txt = f" (prev: {lb.previous_value}, trend: {lb.trend}" if lb.previous_value is not None else f" (trend: {lb.trend}"
            flags = []
            if lb.is_abnormal:
                flags.append(f"ABNORMAL: {lb.abnormality_reason or 'out of range'}")
            if lb.is_sudden_change:
                flags.append("SUDDEN CHANGE")
            if lb.is_persistent_abnormality:
                flags.append("PERSISTENT")
            if lb.is_outdated:
                flags.append("OUTDATED")
            flag_txt = f" [{', '.join(flags)}]" if flags else ""
            lines.append(
                f"- {lb.label}: {lb.value} {lb.unit or ''}{prev_txt}){flag_txt} @ {lb.timestamp}"
            )
    else:
        lines.append("- None observed yet.")

    if snapshot.missing_parameters:
        lines.append(f"\n[MISSING PARAMETERS (NOT ZERO)]: {', '.join(snapshot.missing_parameters)}")

    # Derived Indicators
    if snapshot.derived_indicators:
        lines.append("\n[DERIVED CLINICAL INDICATORS]")
        for d in snapshot.derived_indicators:
            lines.append(f"- {d.name}: {d.value} — {d.interpretation}")

    # XGBoost Risk Trajectory
    r = snapshot.risk_trajectory
    lines.append("\n[MODEL PREDICTION — XGBOOST SEPSIS RISK]")
    if r.current_probability is not None:
        prev_r = f" (prev: {r.previous_probability:.1%}, trend: {r.trend})" if r.previous_probability is not None else ""
        sofa_txt = f" | SOFA: {r.current_sofa_score:.1f}" if r.current_sofa_score is not None else ""
        lines.append(
            f"- Current Risk: {r.current_probability:.1%} [{r.current_risk_level}]{prev_r}{sofa_txt} @ {r.last_updated}"
        )
    else:
        lines.append("- No XGBoost risk prediction available yet.")

    # World Model (Simulated)
    wm = snapshot.world_model
    lines.append("\n[SIMULATED WORLD MODEL PREDICTION — NOT OBSERVED]")
    if wm.available and wm.predicted_risk_trajectory:
        lines.append(f"- Horizon: {wm.horizon_hours or '?'}h | Comparison: {wm.comparison_to_observed or 'N/A'}")
        if wm.predicted_deterioration_signals:
            lines.append(f"- Predicted deterioration signals: {', '.join(wm.predicted_deterioration_signals)}")
    else:
        lines.append("- World Model trajectory unavailable or not yet computed.")

    if snapshot.meaningful_changes_since_last:
        lines.append("\n[CHANGES SINCE PREVIOUS ASSESSMENT]")
        for ch in snapshot.meaningful_changes_since_last:
            lines.append(f"- {ch}")

    if snapshot.recent_events:
        lines.append("\n[RECENT CLINICAL EVENTS]")
        for ev in snapshot.recent_events[:6]:
            lines.append(f"- [{ev.timestamp}] {ev.event_type}: {ev.summary}")

    return "\n".join(lines)


def suggest_questions_for_snapshot(snapshot: Optional[ClinicalStateSnapshot]) -> List[str]:
    """Generate contextual, patient-specific suggested questions."""
    if snapshot is None:
        return [
            "What clinical data is currently available for this patient?",
        ]

    questions: List[str] = []
    risk = snapshot.risk_trajectory
    if risk.trend == "increasing" or risk.current_risk_level in ("HIGH", "CRITICAL"):
        questions.append("Why is this patient's sepsis risk elevated or increasing?")
    else:
        questions.append("What is the current sepsis risk trajectory for this patient?")

    questions.append("What are the most concerning abnormalities and trends right now?")

    if snapshot.meaningful_changes_since_last:
        questions.append("What changed since the previous clinical assessment?")

    if snapshot.missing_parameters:
        questions.append("What missing clinical information or labs would most clarify this assessment?")

    if snapshot.world_model.available and snapshot.world_model.predicted_risk_trajectory:
        questions.append("How does the World Model predicted trajectory compare to observed values?")

    questions.append("Which Surviving Sepsis Campaign guideline evidence supports the top recommendation?")
    return questions[:5]


class ClinicalCopilotService:
    """
    Patient-aware Clinical RAG Copilot service.

    Manages:
    - ChromaDB retrieval + local MiniLM embeddings (reusing existing rag/ modules)
    - Gemini-based structured clinical reasoning & conversational Q&A
    - Per-patient assessment history with stale-response protection
    - Per-patient isolated conversation memory
    """

    def __init__(
        self,
        context_engine: PatientContextEngine,
        vector_store: Optional[ChromaGuidelineStore] = None,
        embedding_service: Any = None,
        llm_client: Any = None,
        gemini_client: Any = None,  # deprecated: use llm_client
        world_model_service: Any = None,
        config: Optional[Dict[str, Any]] = None,
        llm_timeout_seconds: float = 25.0,
    ):
        self.context_engine = context_engine
        self.world_model_service = world_model_service
        self.config = config or load_rag_config()
        self.llm_timeout_seconds = llm_timeout_seconds

        self.generation_model: str = self.config.get(
            "generation_model", "gemini-3.1-flash-lite"
        )
        self.retrieval_top_k: int = int(self.config.get("retrieval_top_k", 5))
        # Use a practical default threshold for clinical queries (0.35-0.7)
        self.retrieval_score_threshold: float = float(
            self.config.get("retrieval_score_threshold", 0.45)
        )

        # Initialize vector store lazily or from injected dependency
        self.vector_store = vector_store
        if self.vector_store is None:
            try:
                self.vector_store = ChromaGuidelineStore.from_config(self.config)
            except Exception as exc:
                logger.warning("ChromaGuidelineStore unavailable for Copilot: %s", exc)
                self.vector_store = None

        self.embedding_service = embedding_service
        if self.embedding_service is None and rag_embedding_config_ready(self.config):
            try:
                self.embedding_service = create_embedding_service(self.config)
            except Exception as exc:
                logger.warning("Embedding service unavailable for Copilot: %s", exc)
                self.embedding_service = None

        from rag.llm_generation import LLMGenerationClient

        self.llm_client = llm_client or gemini_client
        if self.llm_client is None and rag_generation_config_ready(self.config):
            try:
                self.llm_client = LLMGenerationClient.from_config(self.config)
                if not self.llm_client.is_ready:
                    self.llm_client = None
            except Exception as exc:
                logger.warning("LLM generation client unavailable for Copilot: %s", exc)
                self.llm_client = None
        if self.llm_client is not None:
            self.generation_model = self.llm_client.model

        # Per-patient assessment history (newest last)
        self._assessments: Dict[str, List[ClinicalAssessment]] = defaultdict(list)
        # Per-(patient_id, conversation_id) isolated chat history
        self._conversations: Dict[Tuple[str, str], List[CopilotChatMessage]] = defaultdict(list)
        # Per-patient locks to prevent duplicate concurrent assessments
        self._patient_locks: Dict[str, asyncio.Lock] = {}
        self._in_flight: Dict[str, bool] = {}

    def _get_lock(self, patient_id: str) -> asyncio.Lock:
        if patient_id not in self._patient_locks:
            self._patient_locks[patient_id] = asyncio.Lock()
        return self._patient_locks[patient_id]

    @property
    def is_embeddings_ready(self) -> bool:
        return self.vector_store is not None and self.embedding_service is not None

    @property
    def is_generation_ready(self) -> bool:
        return self.llm_client is not None and self.llm_client.is_ready

    def get_status(self, patient_id: str) -> CopilotStatus:
        pid = str(patient_id).strip()
        snap = self.context_engine.get_snapshot(pid, self.world_model_service)
        history = self._assessments.get(pid, [])
        return CopilotStatus(
            patient_id=pid,
            has_patient_context=snap is not None,
            context_version=snap.context_version if snap else 0,
            rag_embeddings_ready=self.is_embeddings_ready,
            rag_generation_ready=self.is_generation_ready,
            world_model_available=bool(
                self.world_model_service and getattr(self.world_model_service, "is_available", False)
            ),
            latest_assessment_id=history[-1].assessment_id if history else None,
            assessment_count=len(history),
            in_flight_reassessment=self._in_flight.get(pid, False),
        )

    def get_latest_assessment(self, patient_id: str) -> Optional[ClinicalAssessment]:
        history = self._assessments.get(str(patient_id).strip(), [])
        return history[-1] if history else None

    def get_assessments(self, patient_id: str) -> List[ClinicalAssessment]:
        return list(reversed(self._assessments.get(str(patient_id).strip(), [])))

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    async def retrieve_guidelines(
        self,
        query: str,
        patient_age: Optional[int] = None,
        top_k: Optional[int] = None,
    ) -> Tuple[List[GuidelineEvidence], Optional[str]]:
        """
        Retrieve relevant guideline passages from ChromaDB.

        Returns:
            (evidence_list, error_message_if_failed)
        """
        if not self.is_embeddings_ready:
            return [], "Guideline vector store or embedding service is unavailable."

        category: Optional[str] = None
        if patient_age is not None:
            category = "pediatric" if patient_age < 18 else "adult"

        try:
            query_embedding = await self.embedding_service.embed_query(query)
            raw_results = await asyncio.to_thread(
                self.vector_store.vector_search,
                query_embedding=query_embedding,
                top_k=top_k or self.retrieval_top_k,
                score_threshold=self.retrieval_score_threshold,
                patient_category=category,
            )
            # Fallback to lower threshold if strict threshold returned 0 results
            if not raw_results and self.retrieval_score_threshold > 0.35:
                raw_results = await asyncio.to_thread(
                    self.vector_store.vector_search,
                    query_embedding=query_embedding,
                    top_k=top_k or self.retrieval_top_k,
                    score_threshold=0.35,
                    patient_category=category,
                )
        except Exception as exc:
            logger.error("ChromaDB retrieval failed: %s", exc)
            return [], f"Guideline retrieval failed: {exc}"

        evidence: List[GuidelineEvidence] = []
        for item in raw_results:
            evidence.append(
                GuidelineEvidence(
                    document=str(item.get("source_file", "unknown")),
                    section=f"Surviving Sepsis Guidelines ({item.get('patient_category', 'general')})",
                    page=int(item["page_number"]) if item.get("page_number") is not None else None,
                    passage=str(item.get("text", "")),
                    chunk_id=item.get("chunk_id"),
                    relevance_score=round(float(item.get("relevance_score", 0.0)), 3),
                )
            )
        return evidence, None

    # ------------------------------------------------------------------
    # Structured Clinical Assessment
    # ------------------------------------------------------------------

    async def generate_assessment(
        self,
        patient_id: str,
        force: bool = False,
    ) -> Optional[ClinicalAssessment]:
        """
        Generate an evidence-grounded, versioned ClinicalAssessment for a patient.

        Implements:
        - Duplicate suppression for same context_version (unless force=True)
        - Stale-response protection (never overwrites a newer context_version)
        - Explicit unavailable / insufficient_evidence states
        """
        pid = str(patient_id).strip()
        lock = self._get_lock(pid)

        async with lock:
            snapshot = self.context_engine.get_snapshot(pid, self.world_model_service)
            if snapshot is None:
                return None

            existing = self.get_latest_assessment(pid)
            if (
                not force
                and existing is not None
                and existing.context_version >= snapshot.context_version
                and existing.status == "ok"
            ):
                return existing

            self._in_flight[pid] = True
            start_ts = time.time()
            try:
                query = build_clinical_query(snapshot)
                evidence, retrieval_err = await self.retrieve_guidelines(
                    query=query, patient_age=snapshot.age
                )

                if retrieval_err or not evidence:
                    assessment = ClinicalAssessment(
                        assessment_id=f"assess_{uuid.uuid4().hex[:10]}",
                        patient_id=pid,
                        hadm_id=snapshot.hadm_id,
                        context_version=snapshot.context_version,
                        simulation_timestamp=snapshot.simulation_timestamp,
                        assessment_timestamp=datetime.now(timezone.utc).isoformat(),
                        clinical_status=snapshot.risk_trajectory.current_risk_level,
                        summary=(
                            "Insufficient guideline evidence retrieved to generate an "
                            "evidence-grounded recommendation."
                        ),
                        recommendations=[],
                        changes_since_previous=snapshot.meaningful_changes_since_last,
                        evidence_sufficient=False,
                        status="insufficient_evidence",
                        status_message=retrieval_err
                        or "No guideline passages met the relevance threshold in ChromaDB.",
                        model_version=self.generation_model,
                        generation_time_ms=int((time.time() - start_ts) * 1000),
                    )
                    self._store_assessment_if_fresh(pid, assessment)
                    return assessment

                if not self.is_generation_ready:
                    assessment = ClinicalAssessment(
                        assessment_id=f"assess_{uuid.uuid4().hex[:10]}",
                        patient_id=pid,
                        hadm_id=snapshot.hadm_id,
                        context_version=snapshot.context_version,
                        simulation_timestamp=snapshot.simulation_timestamp,
                        assessment_timestamp=datetime.now(timezone.utc).isoformat(),
                        clinical_status=snapshot.risk_trajectory.current_risk_level,
                        summary=(
                            "Gemini LLM is not configured or unavailable. "
                            "Retrieved guideline passages are attached, but AI clinical reasoning could not run."
                        ),
                        recommendations=[],
                        changes_since_previous=snapshot.meaningful_changes_since_last,
                        evidence_sufficient=True,
                        status="llm_unavailable",
                        status_message="Set GEMINI_API_KEY in .env.local to enable Gemini clinical reasoning.",
                        model_version="unavailable",
                        generation_time_ms=int((time.time() - start_ts) * 1000),
                    )
                    self._store_assessment_if_fresh(pid, assessment)
                    return assessment

                prompt = self._build_assessment_prompt(snapshot, evidence)
                raw_text = await self._call_llm(prompt)
                assessment = self._parse_assessment_response(
                    raw_text=raw_text,
                    snapshot=snapshot,
                    evidence=evidence,
                    generation_time_ms=int((time.time() - start_ts) * 1000),
                )

                # Stale-response protection: re-check current context version
                latest_snap = self.context_engine.get_snapshot(pid, self.world_model_service)
                if latest_snap and latest_snap.context_version > snapshot.context_version:
                    # Only discard if an even newer assessment was already stored
                    newest = self.get_latest_assessment(pid)
                    if newest and newest.context_version > assessment.context_version:
                        logger.info(
                            "Discarding stale assessment v%s for %s (newer v%s exists)",
                            assessment.context_version,
                            pid,
                            newest.context_version,
                        )
                        return newest

                self._store_assessment_if_fresh(pid, assessment)
                self.context_engine.mark_assessed(snapshot)
                return assessment

            except asyncio.TimeoutError:
                logger.warning("Gemini timeout during assessment for patient %s", pid)
                return ClinicalAssessment(
                    assessment_id=f"assess_{uuid.uuid4().hex[:10]}",
                    patient_id=pid,
                    hadm_id=snapshot.hadm_id,
                    context_version=snapshot.context_version,
                    simulation_timestamp=snapshot.simulation_timestamp,
                    assessment_timestamp=datetime.now(timezone.utc).isoformat(),
                    clinical_status=snapshot.risk_trajectory.current_risk_level,
                    summary="Clinical reasoning timed out while waiting for Gemini.",
                    recommendations=[],
                    changes_since_previous=snapshot.meaningful_changes_since_last,
                    evidence_sufficient=True,
                    status="error",
                    status_message="Gemini request timed out.",
                    model_version=self.generation_model,
                    generation_time_ms=int((time.time() - start_ts) * 1000),
                )
            except Exception as exc:
                logger.error("Assessment generation failed for %s: %s", pid, exc, exc_info=True)
                return ClinicalAssessment(
                    assessment_id=f"assess_{uuid.uuid4().hex[:10]}",
                    patient_id=pid,
                    hadm_id=snapshot.hadm_id,
                    context_version=snapshot.context_version,
                    simulation_timestamp=snapshot.simulation_timestamp,
                    assessment_timestamp=datetime.now(timezone.utc).isoformat(),
                    clinical_status=snapshot.risk_trajectory.current_risk_level,
                    summary="Clinical assessment failed due to an internal error.",
                    recommendations=[],
                    changes_since_previous=snapshot.meaningful_changes_since_last,
                    evidence_sufficient=False,
                    status="error",
                    status_message=str(exc),
                    model_version=self.generation_model,
                    generation_time_ms=int((time.time() - start_ts) * 1000),
                )
            finally:
                self._in_flight[pid] = False

    def _store_assessment_if_fresh(
        self, patient_id: str, assessment: ClinicalAssessment
    ) -> None:
        history = self._assessments[patient_id]
        if history and history[-1].context_version > assessment.context_version:
            logger.info(
                "Skipped storing stale assessment v%s (latest is v%s)",
                assessment.context_version,
                history[-1].context_version,
            )
            return
        history.append(assessment)
        if len(history) > 30:
            del history[0 : len(history) - 30]

    async def _call_llm(self, prompt: str) -> str:
        return await self.llm_client.generate(
            prompt, timeout=self.llm_timeout_seconds
        )

    def _build_assessment_prompt(
        self,
        snapshot: ClinicalStateSnapshot,
        evidence: List[GuidelineEvidence],
    ) -> str:
        patient_ctx = format_patient_context_for_llm(snapshot)
        evidence_block = "\n\n".join(
            [
                f"[EVIDENCE_INDEX={idx} | Document: {ev.document} | Page: {ev.page} | Score: {ev.relevance_score}]\n{ev.passage}"
                for idx, ev in enumerate(evidence)
            ]
        )

        return f"""You are a Clinical Decision Support System (CDSS) Copilot for sepsis assessment.
CRITICAL SAFETY & GROUNDING RULES:
1. This is a decision-support prototype, NOT an autonomous treatment system. Never issue autonomous medication orders, fluid administration commands, or vasopressor initiation orders. Frame all interventions as guideline-supported considerations for qualified clinician assessment.
2. Base recommendations ONLY on the observed patient data and retrieved guideline passages below.
3. NEVER invent patient measurements, trends, or guideline citations. Use ONLY the exact EVIDENCE_INDEX values provided below.
4. Explicitly distinguish observed clinical values, derived features, XGBoost model predictions, and World Model simulated predictions.
5. Do NOT invent a numerical clinical confidence score (e.g. "95% confident"). Describe evidence strength qualitatively (e.g., "Strong guideline support; moderate data completeness").
6. Acknowledge uncertainty and missing information. Never assert causation from correlation.

{patient_ctx}

RETRIEVED SURVIVING SEPSIS CAMPAIGN GUIDELINE PASSAGES:
{evidence_block}

Return ONLY valid JSON matching this exact structure:
{{
  "summary": "2-3 sentence clinical synthesis of the patient's current state and trajectory.",
  "world_model_insights": "Brief comparison of simulated World Model trajectory vs observed state, or null if unavailable.",
  "recommendations": [
    {{
      "priority": 1,
      "title": "Concise clinical consideration title",
      "clinical_concern": "Specific clinical concern grounded in patient observations",
      "supporting_observations": [
        {{
          "parameter": "parameter name",
          "value": "exact observed value & unit",
          "trend": "increasing|decreasing|stable|unknown",
          "source_type": "observed|derived|model_prediction|simulated"
        }}
      ],
      "reasoning": "Why this concern matters for this specific patient right now",
      "evidence_indices": [0],
      "clinical_considerations": ["Guideline-supported consideration for clinician review"],
      "alternatives": ["Alternative consideration if applicable"],
      "precautions": ["Potential contraindications or precautions to check"],
      "missing_information": ["Missing or outdated data that could change this assessment"],
      "evidence_strength": "Qualitative description of guideline evidence & data completeness"
    }}
  ]
}}"""

    def _parse_assessment_response(
        self,
        raw_text: str,
        snapshot: ClinicalStateSnapshot,
        evidence: List[GuidelineEvidence],
        generation_time_ms: int,
    ) -> ClinicalAssessment:
        cleaned = _strip_json_fences(raw_text)
        data = json.loads(cleaned)

        recs: List[StructuredRecommendation] = []
        for idx, item in enumerate(data.get("recommendations", []), start=1):
            # Map evidence_indices strictly to actual retrieved passages
            ev_indices = item.get("evidence_indices") or []
            matched_evidence: List[GuidelineEvidence] = []
            for e_idx in ev_indices:
                if isinstance(e_idx, int) and 0 <= e_idx < len(evidence):
                    matched_evidence.append(evidence[e_idx])
            if not matched_evidence and evidence:
                matched_evidence.append(evidence[0])

            obs_list: List[SupportingObservation] = []
            for obs in item.get("supporting_observations", []):
                if isinstance(obs, dict):
                    src_type = obs.get("source_type", "observed")
                    if src_type not in ("observed", "derived", "model_prediction", "simulated"):
                        src_type = "observed"
                    obs_list.append(
                        SupportingObservation(
                            parameter=str(obs.get("parameter", "")),
                            value=str(obs.get("value", "")),
                            trend=str(obs.get("trend", "unknown")),
                            source_type=src_type,
                        )
                    )

            recs.append(
                StructuredRecommendation(
                    priority=int(item.get("priority", idx)),
                    title=str(item.get("title", f"Clinical Consideration {idx}")),
                    clinical_concern=str(item.get("clinical_concern", "")),
                    supporting_observations=obs_list,
                    reasoning=str(item.get("reasoning", "")),
                    guideline_evidence=matched_evidence,
                    clinical_considerations=[str(x) for x in item.get("clinical_considerations", [])],
                    alternatives=[str(x) for x in item.get("alternatives", [])],
                    precautions=[str(x) for x in item.get("precautions", [])],
                    missing_information=[str(x) for x in item.get("missing_information", [])],
                    evidence_strength=str(
                        item.get("evidence_strength", "Guideline-supported consideration")
                    ),
                )
            )

        recs.sort(key=lambda r: r.priority)

        return ClinicalAssessment(
            assessment_id=f"assess_{uuid.uuid4().hex[:10]}",
            patient_id=snapshot.patient_id,
            hadm_id=snapshot.hadm_id,
            context_version=snapshot.context_version,
            simulation_timestamp=snapshot.simulation_timestamp,
            assessment_timestamp=datetime.now(timezone.utc).isoformat(),
            clinical_status=snapshot.risk_trajectory.current_risk_level,
            summary=str(data.get("summary", "Clinical assessment generated.")),
            recommendations=recs,
            world_model_insights=data.get("world_model_insights"),
            changes_since_previous=snapshot.meaningful_changes_since_last,
            evidence_sufficient=True,
            status="ok",
            model_version=self.generation_model,
            generation_time_ms=generation_time_ms,
        )

    # ------------------------------------------------------------------
    # Interactive Conversational Copilot
    # ------------------------------------------------------------------

    async def chat(
        self,
        patient_id: str,
        question: str,
        conversation_id: Optional[str] = None,
    ) -> CopilotChatResponse:
        """
        Answer a clinician's question using the latest authoritative patient context,
        isolated per-patient conversation history, and fresh ChromaDB guideline retrieval.
        """
        pid = str(patient_id).strip()
        conv_id = conversation_id or f"conv_{pid}"
        snapshot = self.context_engine.get_snapshot(pid, self.world_model_service)

        if snapshot is None:
            return CopilotChatResponse(
                patient_id=pid,
                conversation_id=conv_id,
                context_version=0,
                answer=f"No clinical context is currently available for patient {pid}. Start a simulation or wait for patient events.",
                citations=[],
                suggested_questions=suggest_questions_for_snapshot(None),
                evidence_sufficient=False,
                status="insufficient_evidence",
                status_message="Patient context not initialized.",
            )

        query = build_clinical_query(snapshot, user_question=question)
        evidence, retrieval_err = await self.retrieve_guidelines(
            query=query, patient_age=snapshot.age, top_k=4
        )

        if not self.is_generation_ready:
            return CopilotChatResponse(
                patient_id=pid,
                conversation_id=conv_id,
                context_version=snapshot.context_version,
                simulation_timestamp=snapshot.simulation_timestamp,
                answer=(
                    "Gemini LLM is unavailable (API key not configured). "
                    "I cannot generate a conversational response, though latest patient observations are shown in the Context Panel."
                ),
                citations=evidence,
                suggested_questions=suggest_questions_for_snapshot(snapshot),
                evidence_sufficient=bool(evidence),
                status="llm_unavailable",
                status_message="Set GEMINI_API_KEY in .env.local to enable Copilot chat.",
            )

        conv_key = (pid, conv_id)
        history = self._conversations[conv_key]
        latest_assessment = self.get_latest_assessment(pid)

        prompt = self._build_chat_prompt(
            snapshot=snapshot,
            latest_assessment=latest_assessment,
            evidence=evidence,
            history=history[-6:],
            question=question,
            retrieval_err=retrieval_err,
        )

        try:
            answer_text = (await self._call_llm(prompt)).strip()
            now_iso = datetime.now(timezone.utc).isoformat()
            history.append(
                CopilotChatMessage(
                    role="user",
                    content=question,
                    timestamp=now_iso,
                    context_version=snapshot.context_version,
                )
            )
            history.append(
                CopilotChatMessage(
                    role="assistant",
                    content=answer_text,
                    timestamp=now_iso,
                    context_version=snapshot.context_version,
                    citations=evidence,
                )
            )
            if len(history) > 20:
                del history[0 : len(history) - 20]

            return CopilotChatResponse(
                patient_id=pid,
                conversation_id=conv_id,
                context_version=snapshot.context_version,
                simulation_timestamp=snapshot.simulation_timestamp,
                answer=answer_text,
                citations=evidence,
                suggested_questions=suggest_questions_for_snapshot(snapshot),
                evidence_sufficient=bool(evidence),
                status="ok" if evidence else "insufficient_evidence",
                status_message=retrieval_err,
            )
        except asyncio.TimeoutError:
            return CopilotChatResponse(
                patient_id=pid,
                conversation_id=conv_id,
                context_version=snapshot.context_version,
                simulation_timestamp=snapshot.simulation_timestamp,
                answer="The Copilot request timed out waiting for Gemini. Please try again.",
                citations=[],
                suggested_questions=suggest_questions_for_snapshot(snapshot),
                evidence_sufficient=bool(evidence),
                status="error",
                status_message="Gemini timeout",
            )
        except Exception as exc:
            logger.error("Copilot chat failed for %s: %s", pid, exc, exc_info=True)
            return CopilotChatResponse(
                patient_id=pid,
                conversation_id=conv_id,
                context_version=snapshot.context_version,
                simulation_timestamp=snapshot.simulation_timestamp,
                answer="Unable to complete the Copilot response due to an internal error.",
                citations=[],
                suggested_questions=suggest_questions_for_snapshot(snapshot),
                evidence_sufficient=bool(evidence),
                status="error",
                status_message=str(exc),
            )

    def get_chat_history(
        self, patient_id: str, conversation_id: Optional[str] = None
    ) -> List[CopilotChatMessage]:
        pid = str(patient_id).strip()
        conv_id = conversation_id or f"conv_{pid}"
        return list(self._conversations.get((pid, conv_id), []))

    def _build_chat_prompt(
        self,
        snapshot: ClinicalStateSnapshot,
        latest_assessment: Optional[ClinicalAssessment],
        evidence: List[GuidelineEvidence],
        history: List[CopilotChatMessage],
        question: str,
        retrieval_err: Optional[str],
    ) -> str:
        patient_ctx = format_patient_context_for_llm(snapshot)

        assessment_txt = "No structured assessment generated yet."
        if latest_assessment and latest_assessment.recommendations:
            rec_lines = [
                f"- Priority {r.priority}: {r.title} ({r.clinical_concern})"
                for r in latest_assessment.recommendations[:4]
            ]
            assessment_txt = (
                f"Assessment v{latest_assessment.context_version} ({latest_assessment.assessment_timestamp}): "
                f"{latest_assessment.summary}\n" + "\n".join(rec_lines)
            )

        ev_txt = (
            "\n\n".join(
                f"[{ev.document}, p.{ev.page}, score={ev.relevance_score}]\n{ev.passage}"
                for ev in evidence
            )
            if evidence
            else f"No matching guideline passages retrieved. ({retrieval_err or 'empty result'})"
        )

        hist_txt = (
            "\n".join(f"{m.role.upper()}: {m.content}" for m in history)
            if history
            else "No prior messages in this patient session."
        )

        return f"""You are the SepSense Clinical RAG Copilot assisting a clinician with Patient {snapshot.patient_id}.

SAFETY & GROUNDING RULES:
- Always use the AUTHORITATIVE LATEST PATIENT CONTEXT below for current values (never rely on older chat turns for current measurements).
- Clearly distinguish observed values, derived features, XGBoost risk predictions, and World Model simulated predictions.
- Cite only retrieved guideline documents/pages shown below; if evidence is missing, state that explicitly.
- Never issue autonomous treatment orders; frame options as guideline-supported considerations for clinician judgment.
- Do not fabricate numerical confidence scores.

AUTHORITATIVE LATEST PATIENT CONTEXT:
{patient_ctx}

LATEST STRUCTURED ASSESSMENT:
{assessment_txt}

RETRIEVED GUIDELINE PASSAGES:
{ev_txt}

RECENT CONVERSATION HISTORY (Patient {snapshot.patient_id} only):
{hist_txt}

CLINICIAN QUESTION:
{question}

Provide a clear, concise, clinically grounded response."""
