"""
World Model Patient State

Maintains per-patient observation history used as the GRU rolling window.
Completely separate from ml/streaming/patient_state.py (the XGBoost state).
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Deque, List, Optional, Tuple

import numpy as np

if TYPE_CHECKING:
    from .schemas import ClinicalObservation

from .config import (
    ACT_DIM,
    DYN_DIM,
    MASK_DIM,
    OUTCOME_WINDOW_SIZE,
    STATE_WINDOW_SIZE,
    STATIC_DIM,
)

logger = logging.getLogger(__name__)


@dataclass
class ObservationRecord:
    """
    One time-step stored in patient history.
    Arrays are already normalized and ready for the model.
    """

    timestamp: datetime
    obs_vec:    np.ndarray   # shape (DYN_DIM,)
    mask_vec:   np.ndarray   # shape (MASK_DIM,)
    action_vec: np.ndarray   # shape (ACT_DIM,)  — action taken at this step
    raw_obs:    Optional[Any] = None  # original ClinicalObservation (for re-simulation)


@dataclass
class WorldModelPatientState:
    """
    Per-patient state for the Clinical World Model.

    history is a deque capped at OUTCOME_WINDOW_SIZE so we always
    have enough data for the longest required window.
    """

    patient_id: str
    static_vec: Optional[np.ndarray] = None   # shape (STATIC_DIM,)

    history: Deque[ObservationRecord] = field(
        default_factory=lambda: deque(maxlen=OUTCOME_WINDOW_SIZE)
    )

    created_at:    datetime = field(default_factory=datetime.utcnow)
    last_updated:  datetime = field(default_factory=datetime.utcnow)

    # Last simulation ID generated for this patient
    last_simulation_id: Optional[str] = None
    last_prediction_at: Optional[datetime] = None
    stream_data_class: Optional[str] = None

    def push(
        self,
        timestamp:  datetime,
        obs_vec:    np.ndarray,
        mask_vec:   np.ndarray,
        action_vec: Optional[np.ndarray] = None,
        raw_obs:    Optional[Any] = None,
    ) -> None:
        """Add a new observation to the history."""
        if action_vec is None:
            action_vec = np.zeros(ACT_DIM, dtype=np.float32)
        record = ObservationRecord(
            timestamp=timestamp,
            obs_vec=obs_vec.astype(np.float32),
            mask_vec=mask_vec.astype(np.float32),
            action_vec=action_vec.astype(np.float32),
            raw_obs=raw_obs,
        )
        self.history.append(record)
        self.last_updated = datetime.utcnow()

    def get_state_window(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Return (obs, mask, action) arrays padded to STATE_WINDOW_SIZE.

        Returns
        -------
        obs    : (STATE_WINDOW_SIZE, DYN_DIM)
        mask   : (STATE_WINDOW_SIZE, MASK_DIM)
        action : (STATE_WINDOW_SIZE, ACT_DIM)
        """
        return self._pad_window(STATE_WINDOW_SIZE)

    def get_outcome_window(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Return (obs, mask, action) arrays padded to OUTCOME_WINDOW_SIZE.
        """
        return self._pad_window(OUTCOME_WINDOW_SIZE)

    def _pad_window(
        self, window_size: int
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        records = list(self.history)[-window_size:]
        pad = window_size - len(records)

        obs_list    = [r.obs_vec    for r in records]
        mask_list   = [r.mask_vec   for r in records]
        action_list = [r.action_vec for r in records]

        if pad > 0:
            obs_pad    = [np.zeros(DYN_DIM,  dtype=np.float32)] * pad
            mask_pad   = [np.zeros(MASK_DIM, dtype=np.float32)] * pad
            action_pad = [np.zeros(ACT_DIM,  dtype=np.float32)] * pad
            obs_list    = obs_pad    + obs_list
            mask_list   = mask_pad   + mask_list
            action_list = action_pad + action_list

        return (
            np.array(obs_list,    dtype=np.float32),
            np.array(mask_list,   dtype=np.float32),
            np.array(action_list, dtype=np.float32),
        )

    @property
    def observation_count(self) -> int:
        return len(self.history)

    @property
    def latest_timestamp(self) -> Optional[datetime]:
        if self.history:
            return self.history[-1].timestamp
        return None

    @property
    def oldest_timestamp(self) -> Optional[datetime]:
        if self.history:
            return self.history[0].timestamp
        return None


class WorldModelStateStore:
    """
    In-memory store for all patients' World Model states.
    Thread-safe for asyncio (single-threaded event loop).
    """

    def __init__(self, ttl_hours: float = 24.0):
        self._states: dict[str, WorldModelPatientState] = {}
        self._ttl_hours = ttl_hours

    def get_or_create(self, patient_id: str) -> WorldModelPatientState:
        if patient_id not in self._states:
            self._states[patient_id] = WorldModelPatientState(patient_id=patient_id)
        return self._states[patient_id]

    def get(self, patient_id: str) -> Optional[WorldModelPatientState]:
        return self._states.get(patient_id)

    def has(self, patient_id: str) -> bool:
        return patient_id in self._states

    def cleanup_expired(self) -> int:
        now = datetime.utcnow()
        expired = [
            pid for pid, state in self._states.items()
            if (now - state.last_updated).total_seconds() / 3600 > self._ttl_hours
        ]
        for pid in expired:
            del self._states[pid]
        if expired:
            logger.info(f"Cleaned up {len(expired)} expired World Model states")
        return len(expired)

    def all_patient_ids(self) -> List[str]:
        return list(self._states.keys())
