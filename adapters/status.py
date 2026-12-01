"""Adapter runtime status models."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"


class RuntimeState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    ERROR = "error"


class AdapterStatus(BaseModel):
    plugin_id: str
    name: str
    description: str
    connection: ConnectionState = ConnectionState.DISCONNECTED
    runtime: RuntimeState = RuntimeState.STOPPED
    data_class: str
    enabled: bool = True
    last_error: Optional[str] = None
    tick_count: int = 0
    totals: dict[str, int] = Field(default_factory=dict)
    events_per_second: float = 0.0
    config: dict[str, Any] = Field(default_factory=dict)
    paused: bool = False