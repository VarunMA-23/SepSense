"""
Streaming Copilot Bridge - Connects live Kafka/SSE events to PatientContextEngine
and ClinicalCopilotService with debounced, deterioration-aware reassessment.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Callable, Coroutine, Dict, Optional

from rag.clinical_copilot import ClinicalCopilotService
from rag.patient_context import PatientContextEngine

logger = logging.getLogger(__name__)


class StreamingCopilotBridge:
    """
    Receives streaming events from UnifiedConsumer, updates PatientContextEngine,
    batches rapid tick events, and schedules async clinical reassessments.
    """

    def __init__(
        self,
        context_engine: PatientContextEngine,
        copilot_service: ClinicalCopilotService,
        broadcast_callback: Optional[Callable[[dict], Coroutine]] = None,
        debounce_seconds: float = 2.0,
        reassess_interval_seconds: Optional[float] = None,
    ):
        self.context_engine = context_engine
        self.copilot_service = copilot_service
        self._broadcast_callback = broadcast_callback
        self.debounce_seconds = debounce_seconds
        self.reassess_interval_seconds = (
            reassess_interval_seconds
            if reassess_interval_seconds is not None
            else float(os.getenv("COPILOT_REASSESS_INTERVAL_SECONDS", "15.0"))
        )
        self.auto_reassess_enabled = os.getenv(
            "COPILOT_AUTO_REASSESS_ENABLED", "true"
        ).strip().lower() in ("1", "true", "yes")

        self._pending_tasks: Dict[str, asyncio.Task] = {}
        self._last_reassess_at: Dict[str, float] = {}

    def set_broadcast_callback(
        self, callback: Callable[[dict], Coroutine]
    ) -> None:
        self._broadcast_callback = callback

    def on_admission(self, event_data: dict) -> None:
        pid = self.context_engine.on_admission(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def on_icu(self, event_data: dict) -> None:
        pid = self.context_engine.on_icu(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def on_vitals(self, event_data: dict) -> None:
        pid = self.context_engine.on_vitals(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def on_lab(self, event_data: dict) -> None:
        pid = self.context_engine.on_lab(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def on_sepsis_alert(self, event_data: dict) -> None:
        pid = self.context_engine.on_sepsis_alert(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def on_world_model_update(self, event_data: dict) -> None:
        pid = self.context_engine.on_world_model_update(event_data)
        if pid:
            self._maybe_schedule_reassessment(pid)

    def _maybe_schedule_reassessment(self, patient_id: str) -> None:
        if not self.auto_reassess_enabled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        should, is_urgent, reasons = self.context_engine.should_reassess(
            patient_id, world_model_service=self.copilot_service.world_model_service
        )
        if not should:
            return

        # If a reassessment task is already pending, let it batch this update
        existing = self._pending_tasks.get(patient_id)
        if existing and not existing.done():
            return

        elapsed = time.monotonic() - self._last_reassess_at.get(patient_id, 0.0)
        if is_urgent or self._last_reassess_at.get(patient_id) is None:
            delay = self.debounce_seconds
        elif elapsed >= self.reassess_interval_seconds:
            delay = self.debounce_seconds
        else:
            delay = max(self.debounce_seconds, self.reassess_interval_seconds - elapsed)

        logger.debug(
            "Scheduling clinical reassessment for %s in %.1fs (urgent=%s, reasons=%s)",
            patient_id,
            delay,
            is_urgent,
            reasons,
        )
        self._pending_tasks[patient_id] = loop.create_task(
            self._run_delayed_reassessment(patient_id, delay)
        )

    async def _run_delayed_reassessment(self, patient_id: str, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)

            should, _, _ = self.context_engine.should_reassess(
                patient_id, world_model_service=self.copilot_service.world_model_service
            )
            if not should:
                return

            assessment = await self.copilot_service.generate_assessment(patient_id)
            self._last_reassess_at[patient_id] = time.monotonic()

            if assessment and self._broadcast_callback is not None:
                await self._broadcast_callback(assessment.model_dump())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error(
                "Background clinical reassessment failed for %s: %s",
                patient_id,
                exc,
                exc_info=True,
            )

    def stop(self) -> None:
        for task in self._pending_tasks.values():
            if not task.done():
                task.cancel()
        self._pending_tasks.clear()
