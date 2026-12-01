"""AdapterManager: lifecycle, single active primary source, threaded tick loop."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any, Optional

from adapters.base import BaseDataSourceAdapter
from adapters.registry import create_adapter, list_plugin_ids
from adapters.status import ConnectionState, RuntimeState

logger = logging.getLogger(__name__)


class AdapterManager:
    """Runs one primary adapter at a time, tied to a SimulationClock."""

    def __init__(self):
        self._adapters: dict[str, BaseDataSourceAdapter] = {}
        self._active_id: Optional[str] = None
        self._clock = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._tick_interval = 2.0
        self._max_ticks: Optional[int] = None
        self._tick_count = 0
        self._lock = threading.RLock()
        self._last_error: Optional[str] = None

        for pid in list_plugin_ids():
            adapter = create_adapter(pid)
            self._adapters[pid] = adapter
            try:
                adapter.connect()
            except Exception as exc:
                logger.warning("Plugin %s not connected: %s", pid, exc)
                if hasattr(adapter, "_connection"):
                    adapter._connection = ConnectionState.ERROR  # noqa: SLF001
                if hasattr(adapter, "_last_error"):
                    adapter._last_error = str(exc)  # noqa: SLF001

    def set_clock(self, clock) -> None:
        self._clock = clock

    def list_plugins(self) -> list[dict[str, Any]]:
        return [
            {
                "plugin_id": a.plugin_id,
                "name": a.name,
                "description": a.description,
                "data_class": a.data_class,
                "version": a.version,
            }
            for a in self._adapters.values()
        ]

    def get_status(self, plugin_id: str) -> dict[str, Any]:
        adapter = self._require_adapter(plugin_id)
        status = adapter.get_status()
        payload = status.model_dump()
        payload["is_primary"] = plugin_id == self._active_id
        return payload

    def get_all_status(self) -> list[dict[str, Any]]:
        return [self.get_status(pid) for pid in self._adapters]

    def configure(self, plugin_id: str, config: dict[str, Any]) -> dict[str, Any]:
        adapter = self._require_adapter(plugin_id)
        if self._active_id == plugin_id and self._running:
            raise RuntimeError("Stop plugin before reconfiguring")
        adapter.configure(config)
        return self.get_status(plugin_id)

    def start_plugin(
        self,
        plugin_id: str,
        config: dict[str, Any],
        *,
        tick_interval: float = 2.0,
        max_ticks: Optional[int] = None,
        tick_minutes: Optional[int] = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running:
                raise RuntimeError(
                    f"Plugin {self._active_id} already running. Stop it first."
                )
            if not self._clock:
                raise RuntimeError("Simulation clock not initialized")

            adapter = self._require_adapter(plugin_id)
            if adapter.get_status().connection != ConnectionState.CONNECTED:
                adapter.connect()

            start_time = config.get("start_time")
            if not start_time:
                start_time = self._clock.get_status()["current_time"]
                config["start_time"] = start_time
            self._clock.reset(start_time)
            if tick_minutes is not None:
                from datetime import timedelta

                self._clock.tick_size = timedelta(minutes=int(tick_minutes))

            adapter.start(config)
            self._active_id = plugin_id
            self._tick_interval = tick_interval
            self._max_ticks = max_ticks
            self._tick_count = 0
            self._running = True
            self._clock.set_running(True)
            self._last_error = None

            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()
            logger.info("Started primary plugin %s", plugin_id)
            return self.get_status(plugin_id)

    def stop_plugin(self, plugin_id: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            pid = plugin_id or self._active_id
            if not pid:
                return {"message": "No active plugin", "status": "stopped"}

            self._running = False
            if self._clock:
                self._clock.set_running(False)

            adapter = self._adapters.get(pid)
            if adapter:
                adapter.stop()

            if self._thread:
                self._thread.join(timeout=10.0)
                self._thread = None

            self._active_id = None
            logger.info("Stopped plugin %s", pid)
            return self.get_status(pid)

    def pause_plugin(self, plugin_id: str) -> dict[str, Any]:
        adapter = self._require_adapter(plugin_id)
        adapter.pause()
        return self.get_status(plugin_id)

    def resume_plugin(self, plugin_id: str) -> dict[str, Any]:
        adapter = self._require_adapter(plugin_id)
        adapter.resume()
        return self.get_status(plugin_id)

    def reset_plugin(self, plugin_id: str, config: dict[str, Any]) -> dict[str, Any]:
        self.stop_plugin(plugin_id)
        return self.start_plugin(plugin_id, config)

    def shutdown(self) -> None:
        if self._active_id:
            try:
                self.stop_plugin(self._active_id)
            except Exception:
                pass
        for adapter in self._adapters.values():
            try:
                adapter.disconnect()
            except Exception:
                pass

    def _require_adapter(self, plugin_id: str) -> BaseDataSourceAdapter:
        if plugin_id not in self._adapters:
            raise KeyError(f"Unknown plugin: {plugin_id}")
        return self._adapters[plugin_id]

    def _run_loop(self) -> None:
        adapter = self._adapters.get(self._active_id)
        if not adapter or not self._clock:
            return

        while self._running and self._clock.is_running:
            if self._max_ticks and self._tick_count >= self._max_ticks:
                break

            try:
                if adapter.get_status().runtime == RuntimeState.PAUSED:
                    time.sleep(self._tick_interval)
                    continue

                window_start, window_end = self._clock.get_current_window()
                sim_time = window_start.strftime("%Y-%m-%d %H:%M:%S")
                ws = sim_time
                we = window_end.strftime("%Y-%m-%d %H:%M:%S")

                counts = adapter.process_tick(ws, we, sim_time)
                total = sum(counts.values())
                if total:
                    logger.info(
                        "Adapter %s tick %s: %s",
                        self._active_id,
                        self._tick_count + 1,
                        counts,
                    )

                self._tick_count += 1
                self._clock.tick()
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("Adapter loop error")
                adapter._last_error = str(exc)  # noqa: SLF001
                break

            time.sleep(self._tick_interval)

        self._running = False
        if self._clock:
            self._clock.set_running(False)

    def simulation_status_compat(self) -> dict[str, Any]:
        """Shape compatible with legacy /status endpoint."""
        pid = self._active_id
        if not pid:
            return {
                "status": "stopped",
                "running": False,
                "config": None,
                "tick_count": 0,
                "totals": {},
                "active_plugin_id": None,
            }
        st = self.get_status(pid)
        return {
            "status": "running" if self._running else "stopped",
            "running": self._running,
            "config": st.get("config"),
            "tick_count": st.get("tick_count", 0),
            "totals": st.get("totals", {}),
            "active_plugin_id": pid,
        }