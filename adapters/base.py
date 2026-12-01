"""Base contract for data source adapters."""

from __future__ import annotations

import abc
from typing import Any, Optional

from adapters.status import AdapterStatus


class BaseDataSourceAdapter(abc.ABC):
    """Common lifecycle for all event source plugins."""

    plugin_id: str
    name: str
    description: str
    data_class: str
    version: str = "1.0.0"

    @abc.abstractmethod
    def connect(self) -> None:
        """Prepare resources (Kafka publisher, DB handles, RNG)."""

    @abc.abstractmethod
    def disconnect(self) -> None:
        """Release resources."""

    @abc.abstractmethod
    def start(self, config: dict[str, Any]) -> None:
        """Begin generation/replay (non-blocking; manager runs the loop)."""

    @abc.abstractmethod
    def stop(self) -> None:
        """Signal the generation loop to stop."""

    @abc.abstractmethod
    def get_status(self) -> AdapterStatus:
        """Snapshot of connection and statistics."""

    def pause(self) -> None:
        """Optional pause; default no-op."""

    def resume(self) -> None:
        """Optional resume; default no-op."""

    def reset(self, config: Optional[dict[str, Any]] = None) -> None:
        """Optional reset state; default no-op."""

    def configure(self, config: dict[str, Any]) -> None:
        """Update settings while stopped; default stores on status only."""

    def process_tick(
        self, window_start: str, window_end: str, simulation_time: str
    ) -> dict[str, int]:
        """
        Produce events for the current simulation window.
        Called from the manager thread on each clock tick.
        """
        raise NotImplementedError(f"{self.plugin_id} does not implement tick-based replay")