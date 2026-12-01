"""
Clinical Copilot API Routes

Endpoints:
    GET  /api/patients/{patient_id}/clinical-context
    POST /api/patients/{patient_id}/clinical-assessment
    GET  /api/patients/{patient_id}/recommendations
    GET  /api/patients/{patient_id}/assessments
    POST /api/patients/{patient_id}/copilot/chat
    GET  /api/patients/{patient_id}/copilot/chat/history
    GET  /api/patients/{patient_id}/copilot/suggested-questions
    GET  /api/patients/{patient_id}/copilot/status
"""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from rag.clinical_copilot import ClinicalCopilotService, suggest_questions_for_snapshot
from rag.context_schemas import (
    ClinicalAssessment,
    ClinicalStateSnapshot,
    CopilotChatMessage,
    CopilotChatRequest,
    CopilotChatResponse,
    CopilotStatus,
)
from rag.patient_context import PatientContextEngine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/patients", tags=["Clinical Copilot"])

_context_engine: Optional[PatientContextEngine] = None
_copilot_service: Optional[ClinicalCopilotService] = None


def set_copilot_services(
    context_engine: PatientContextEngine,
    copilot_service: ClinicalCopilotService,
) -> None:
    """Called once at application startup to register Copilot services."""
    global _context_engine, _copilot_service
    _context_engine = context_engine
    _copilot_service = copilot_service


def get_context_engine() -> PatientContextEngine:
    if _context_engine is None:
        raise HTTPException(
            status_code=503,
            detail="Patient Context Engine not initialized.",
        )
    return _context_engine


def get_copilot_service() -> ClinicalCopilotService:
    if _copilot_service is None:
        raise HTTPException(
            status_code=503,
            detail="Clinical Copilot service not initialized.",
        )
    return _copilot_service


@router.get(
    "/{patient_id}/copilot/status",
    response_model=CopilotStatus,
    summary="Clinical Copilot readiness and patient context status",
)
async def copilot_status(
    patient_id: str = Path(..., description="Patient subject_id"),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> CopilotStatus:
    return service.get_status(patient_id)


@router.get(
    "/{patient_id}/clinical-context",
    response_model=ClinicalStateSnapshot,
    summary="Get latest structured patient clinical context",
)
async def get_clinical_context(
    patient_id: str = Path(..., description="Patient subject_id"),
    engine: PatientContextEngine = Depends(get_context_engine),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> ClinicalStateSnapshot:
    snapshot = engine.get_snapshot(
        patient_id, world_model_service=service.world_model_service
    )
    if snapshot is None:
        raise HTTPException(
            status_code=404,
            detail=f"No clinical context tracked yet for patient '{patient_id}'.",
        )
    return snapshot


@router.post(
    "/{patient_id}/clinical-assessment",
    response_model=ClinicalAssessment,
    summary="Generate a new evidence-grounded clinical assessment",
)
async def generate_clinical_assessment(
    patient_id: str = Path(..., description="Patient subject_id"),
    force: bool = Query(False, description="Force regeneration even if context unchanged"),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> ClinicalAssessment:
    assessment = await service.generate_assessment(patient_id, force=force)
    if assessment is None:
        raise HTTPException(
            status_code=404,
            detail=f"No clinical context tracked yet for patient '{patient_id}'.",
        )
    return assessment


@router.get(
    "/{patient_id}/recommendations",
    response_model=Optional[ClinicalAssessment],
    summary="Get latest clinical assessment and structured recommendations",
)
async def get_latest_recommendations(
    patient_id: str = Path(..., description="Patient subject_id"),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> Optional[ClinicalAssessment]:
    return service.get_latest_assessment(patient_id)


@router.get(
    "/{patient_id}/assessments",
    response_model=List[ClinicalAssessment],
    summary="Get historical clinical assessments for a patient",
)
async def get_assessment_history(
    patient_id: str = Path(..., description="Patient subject_id"),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> List[ClinicalAssessment]:
    return service.get_assessments(patient_id)


@router.post(
    "/{patient_id}/copilot/chat",
    response_model=CopilotChatResponse,
    summary="Ask a patient-aware clinical question",
)
async def copilot_chat(
    patient_id: str = Path(..., description="Patient subject_id"),
    request: CopilotChatRequest = ...,
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> CopilotChatResponse:
    return await service.chat(
        patient_id=patient_id,
        question=request.question,
        conversation_id=request.conversation_id,
    )


@router.get(
    "/{patient_id}/copilot/chat/history",
    response_model=List[CopilotChatMessage],
    summary="Get isolated conversation history for a patient",
)
async def copilot_chat_history(
    patient_id: str = Path(..., description="Patient subject_id"),
    conversation_id: Optional[str] = Query(None),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> List[CopilotChatMessage]:
    return service.get_chat_history(patient_id, conversation_id=conversation_id)


@router.get(
    "/{patient_id}/copilot/suggested-questions",
    response_model=List[str],
    summary="Get contextual suggested questions for a patient",
)
async def copilot_suggested_questions(
    patient_id: str = Path(..., description="Patient subject_id"),
    engine: PatientContextEngine = Depends(get_context_engine),
    service: ClinicalCopilotService = Depends(get_copilot_service),
) -> List[str]:
    snap = engine.get_snapshot(
        patient_id, world_model_service=service.world_model_service
    )
    return suggest_questions_for_snapshot(snap)
