"""
Comprehensive tests for the Patient-Aware Clinical RAG Copilot.

Uses mocked embeddings, ChromaDB vector store, and Gemini LLM so the full suite
runs deterministically without network access or paid API calls.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.api.copilot_bridge import StreamingCopilotBridge
from rag.clinical_copilot import (
    ClinicalCopilotService,
    build_clinical_query,
    format_patient_context_for_llm,
)
from rag.patient_context import PatientContextEngine


def _make_admission(pid: str, hadm_id: str, age: int = 64, ts: str = "2026-01-01T10:00:00"):
    return {
        "event_type": "ADMISSION",
        "event_time": ts,
        "patient": {"subject_id": pid, "age": age, "gender": "F"},
        "admission": {"hadm_id": hadm_id, "type": "URGENT", "location": "EMERGENCY ROOM"},
        "provenance": {"data_class": "SYNTHETIC", "simulation_time": ts},
        "clinical_context": {"comorbidities": {"diabetes": True}},
    }


def _make_vital(pid: str, itemid: int, label: str, value: float, unit: str, ts: str):
    return {
        "event_type": "CHARTEVENT",
        "event_time": ts,
        "patient": {"subject_id": pid},
        "chartevent": {
            "itemid": itemid,
            "label": label,
            "category": "Routine Vital Signs",
            "param_type": "Numeric",
            "value_numeric": value,
            "unit": unit,
        },
        "provenance": {"data_class": "SYNTHETIC", "simulation_time": ts},
    }


def _make_lab(pid: str, test_name: str, value: float, unit: str, flag: str, ts: str):
    return {
        "event_type": "LAB",
        "event_time": ts,
        "patient": {"subject_id": pid},
        "lab": {
            "labevent_id": f"{pid}-{test_name}-{ts}",
            "test_name": test_name,
            "itemid": 50813,
            "value_numeric": value,
            "unit": unit,
            "flag": flag,
        },
        "provenance": {"data_class": "SYNTHETIC", "simulation_time": ts},
    }


def _make_alert(pid: str, prob: float, risk_level: str, sofa: float, ts: str):
    return {
        "event_type": "SEPSIS_ALERT",
        "event_time": ts,
        "patient": {"subject_id": pid},
        "admission": {"hadm_id": "99000001"},
        "prediction": {
            "sepsis_probability": prob,
            "risk_level": risk_level,
            "model_version": "v1",
            "sofa_score": sofa,
        },
    }


def _mock_rag_deps(chunks=None, llm_json=None, llm_text=None, raise_chroma=False, raise_llm=False):
    embedding_service = MagicMock()
    embedding_service.embed_query = AsyncMock(return_value=[0.1] * 384)

    vector_store = MagicMock()
    if raise_chroma:
        vector_store.vector_search.side_effect = RuntimeError("ChromaDB connection failed")
    else:
        vector_store.vector_search.return_value = (
            chunks
            if chunks is not None
            else [
                {
                    "text": "Administer broad-spectrum antimicrobials within 1 hour and measure lactate.",
                    "source_file": "sepsis_adult.pdf",
                    "page_number": 14,
                    "chunk_index": 2,
                    "patient_category": "adult",
                    "relevance_score": 0.89,
                    "chunk_id": "chunk_001",
                }
            ]
        )

    gemini_client = MagicMock()
    if raise_llm:
        gemini_client.aio.models.generate_content = AsyncMock(
            side_effect=RuntimeError("Gemini API error")
        )
    else:
        payload = llm_text or json.dumps(
            llm_json
            or {
                "summary": "Patient shows worsening tachycardia and hyperlactatemia.",
                "world_model_insights": None,
                "recommendations": [
                    {
                        "priority": 1,
                        "title": "Urgent clinical reassessment for worsening perfusion",
                        "clinical_concern": "Rising lactate and persistent tachycardia",
                        "supporting_observations": [
                            {
                                "parameter": "lactate",
                                "value": "4.0 mmol/L",
                                "trend": "increasing",
                                "source_type": "observed",
                            }
                        ],
                        "reasoning": "Elevated lactate indicates potential tissue hypoperfusion.",
                        "evidence_indices": [0, 99],  # 99 should be filtered out
                        "clinical_considerations": ["Consider Hour-1 Bundle reassessment"],
                        "alternatives": ["Repeat lactate within 2-4 hours"],
                        "precautions": ["Assess volume status before fluid bolus"],
                        "missing_information": ["Blood culture results"],
                        "evidence_strength": "Strong guideline support; moderate data completeness",
                    }
                ],
            }
        )
        gemini_client.aio.models.generate_content = AsyncMock(
            return_value=SimpleNamespace(text=payload)
        )

    return embedding_service, vector_store, gemini_client


# ------------------------------------------------------------------
# 1-4. Patient Context Engine Tests
# ------------------------------------------------------------------


def test_patient_context_construction_and_missing_values():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("90000001", "99000001"))
    engine.on_vitals(_make_vital("90000001", 220045, "Heart Rate", 118.0, "bpm", "2026-01-01T10:15:00"))

    snap = engine.get_snapshot("90000001")
    assert snap is not None
    assert snap.patient_id == "90000001"
    assert snap.data_source == "SYNTHETIC"
    assert snap.vitals["heart_rate"].value == 118.0
    assert snap.vitals["heart_rate"].is_abnormal is True
    # Missing parameters must NEVER be treated as zero
    assert "sbp" not in snap.vitals
    assert "lactate" not in snap.labs
    assert "sbp" in snap.missing_parameters
    assert "lactate" in snap.missing_parameters


def test_temporal_trends_and_sudden_change():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 88.0, "bpm", "2026-01-01T10:00:00"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 124.0, "bpm", "2026-01-01T10:15:00"))

    engine.on_lab(_make_lab("p1", "Lactate", 2.2, "mmol/L", "ABNORMAL", "2026-01-01T10:00:00"))
    engine.on_lab(_make_lab("p1", "Lactate", 4.1, "mmol/L", "ABNORMAL", "2026-01-01T10:15:00"))

    snap = engine.get_snapshot("p1")
    hr = snap.vitals["heart_rate"]
    assert hr.previous_value == 88.0
    assert hr.value == 124.0
    assert hr.trend == "increasing"
    assert hr.is_sudden_change is True

    lac = snap.labs["lactate"]
    assert lac.trend == "increasing"
    assert lac.is_persistent_abnormality is True


def test_patient_isolation_no_cross_leakage():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("patient_A", "hA", age=70))
    engine.on_lab(_make_lab("patient_A", "Lactate", 5.2, "mmol/L", "ABNORMAL", "2026-01-01T10:00:00"))

    engine.on_admission(_make_admission("patient_B", "hB", age=32))
    engine.on_vitals(_make_vital("patient_B", 220045, "Heart Rate", 74.0, "bpm", "2026-01-01T10:00:00"))

    snap_a = engine.get_snapshot("patient_A")
    snap_b = engine.get_snapshot("patient_B")

    assert "lactate" in snap_a.labs
    assert "lactate" not in snap_b.labs
    assert "heart_rate" not in snap_a.vitals
    assert snap_b.vitals["heart_rate"].value == 74.0


# ------------------------------------------------------------------
# 5-8. RAG Retrieval, Grounding & Citations Tests
# ------------------------------------------------------------------


def test_rag_structured_recommendation_and_citation_grounding():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_lab(_make_lab("p1", "Lactate", 4.0, "mmol/L", "ABNORMAL", "2026-01-01T10:00:00"))
    engine.on_sepsis_alert(_make_alert("p1", 0.78, "HIGH", 4.0, "2026-01-01T10:00:00"))

    emb, vs, llm = _mock_rag_deps()
    copilot = ClinicalCopilotService(
        context_engine=engine,
        vector_store=vs,
        embedding_service=emb,
        gemini_client=llm,
    )

    assessment = asyncio.run(copilot.generate_assessment("p1"))
    assert assessment is not None
    assert assessment.status == "ok"
    assert len(assessment.recommendations) == 1
    rec = assessment.recommendations[0]
    assert rec.priority == 1
    assert len(rec.guideline_evidence) == 1
    # Out-of-bounds index 99 was filtered out; only real ChromaDB chunk remains
    assert rec.guideline_evidence[0].document == "sepsis_adult.pdf"
    assert rec.guideline_evidence[0].page == 14


def test_missing_retrieval_evidence_handled_safely():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 110.0, "bpm", "2026-01-01T10:00:00"))

    emb, vs, llm = _mock_rag_deps(chunks=[])
    copilot = ClinicalCopilotService(
        context_engine=engine,
        vector_store=vs,
        embedding_service=emb,
        gemini_client=llm,
    )

    assessment = asyncio.run(copilot.generate_assessment("p1"))
    assert assessment.status == "insufficient_evidence"
    assert assessment.evidence_sufficient is False
    assert assessment.recommendations == []
    llm.aio.models.generate_content.assert_not_called()


# ------------------------------------------------------------------
# 9-11. Simulation Integration, Deduplication & Stale Protection
# ------------------------------------------------------------------


def test_duplicate_context_version_does_not_duplicate_assessment():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 115.0, "bpm", "2026-01-01T10:00:00"))

    emb, vs, llm = _mock_rag_deps()
    copilot = ClinicalCopilotService(
        context_engine=engine,
        vector_store=vs,
        embedding_service=emb,
        gemini_client=llm,
    )

    a1 = asyncio.run(copilot.generate_assessment("p1"))
    a2 = asyncio.run(copilot.generate_assessment("p1"))
    assert a1.assessment_id == a2.assessment_id
    assert llm.aio.models.generate_content.call_count == 1


def test_stale_response_cannot_overwrite_newer_assessment():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 110.0, "bpm", "2026-01-01T10:00:00"))

    emb, vs, llm = _mock_rag_deps()
    copilot = ClinicalCopilotService(
        context_engine=engine,
        vector_store=vs,
        embedding_service=emb,
        gemini_client=llm,
    )

    newer = asyncio.run(copilot.generate_assessment("p1"))
    assert newer.context_version == 2

    # Simulate an older stale assessment arriving late
    stale = newer.model_copy(update={"assessment_id": "stale_old", "context_version": 1})
    copilot._store_assessment_if_fresh("p1", stale)

    assert copilot.get_latest_assessment("p1").assessment_id == newer.assessment_id


def test_simulation_bridge_batches_and_triggers_reassessment():
    async def _run():
        engine = PatientContextEngine()
        emb, vs, llm = _mock_rag_deps()
        copilot = ClinicalCopilotService(
            context_engine=engine,
            vector_store=vs,
            embedding_service=emb,
            gemini_client=llm,
        )
        broadcasts = []

        async def _on_broadcast(payload):
            broadcasts.append(payload)

        bridge = StreamingCopilotBridge(
            context_engine=engine,
            copilot_service=copilot,
            broadcast_callback=_on_broadcast,
            debounce_seconds=0.05,
            reassess_interval_seconds=0.1,
        )
        bridge.on_admission(_make_admission("p1", "h1"))
        bridge.on_vitals(_make_vital("p1", 220045, "Heart Rate", 122.0, "bpm", "2026-01-01T10:00:00"))
        await asyncio.sleep(0.15)
        bridge.stop()
        assert len(broadcasts) == 1
        assert broadcasts[0]["patient_id"] == "p1"

    asyncio.run(_run())


# ------------------------------------------------------------------
# 12-14. Chatbot Fresh Context, World Model Separation & Failure Safety
# ------------------------------------------------------------------


def test_chatbot_uses_latest_patient_context_and_isolates_patients():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 95.0, "bpm", "2026-01-01T10:00:00"))

    emb, vs, llm = _mock_rag_deps(llm_text="Heart rate is now 132 bpm and rising.")
    copilot = ClinicalCopilotService(
        context_engine=engine,
        vector_store=vs,
        embedding_service=emb,
        gemini_client=llm,
    )

    # Advance simulation with a new vital before asking the chatbot
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 132.0, "bpm", "2026-01-01T10:15:00"))
    resp = asyncio.run(copilot.chat("p1", "Why is heart rate concerning?"))
    assert resp.status == "ok"
    assert resp.context_version == 3
    prompt_sent = llm.aio.models.generate_content.call_args.kwargs["contents"]
    assert "132.0 bpm" in prompt_sent


def test_world_model_remains_separate_from_observations():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 90.0, "bpm", "2026-01-01T10:00:00"))
    engine.on_world_model_update(
        {
            "patient_id": "p1",
            "horizon_hours": 6.0,
            "trajectory": [{"hour": 6, "sepsis_risk": 0.81}],
            "deterioration_signals": ["Predicted MAP drop"],
        }
    )

    snap = engine.get_snapshot("p1")
    assert snap.world_model.available is True
    assert snap.world_model.is_simulated is True
    assert "sepsis_risk" not in snap.vitals
    formatted = format_patient_context_for_llm(snap)
    assert "[SIMULATED WORLD MODEL PREDICTION — NOT OBSERVED]" in formatted


def test_gemini_and_chromadb_failures_do_not_crash():
    engine = PatientContextEngine()
    engine.on_admission(_make_admission("p1", "h1"))
    engine.on_vitals(_make_vital("p1", 220045, "Heart Rate", 118.0, "bpm", "2026-01-01T10:00:00"))

    # ChromaDB failure
    emb1, vs1, llm1 = _mock_rag_deps(raise_chroma=True)
    copilot_chroma_err = ClinicalCopilotService(
        context_engine=engine, vector_store=vs1, embedding_service=emb1, gemini_client=llm1
    )
    a_chroma = asyncio.run(copilot_chroma_err.generate_assessment("p1"))
    assert a_chroma.status == "insufficient_evidence"

    # Gemini failure
    emb2, vs2, llm2 = _mock_rag_deps(raise_llm=True)
    copilot_llm_err = ClinicalCopilotService(
        context_engine=engine, vector_store=vs2, embedding_service=emb2, gemini_client=llm2
    )
    a_llm = asyncio.run(copilot_llm_err.generate_assessment("p1"))
    assert a_llm.status == "error"

    # Gemini unavailable (no key/client)
    copilot_no_llm = ClinicalCopilotService(
        context_engine=engine, vector_store=vs2, embedding_service=emb2, gemini_client=None,
        config={"generation_model": "gemini-3.1-flash-lite"},
    )
    copilot_no_llm.gemini_client = None
    a_unavail = asyncio.run(copilot_no_llm.generate_assessment("p1"))
    assert a_unavail.status == "llm_unavailable"
