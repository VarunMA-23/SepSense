"""
Producer Service - Adapter-based event sources with embedded simulation clock.

Runs on port 9001.
"""

import sys
import logging
import asyncio
from pathlib import Path
from typing import Any, Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).parent.parent))

from coordinator.clock_service import SimulationClock
from adapters.manager import AdapterManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

clock: Optional[SimulationClock] = None
adapter_manager: Optional[AdapterManager] = None


class ClockConfig(BaseModel):
    start_time: str
    tick_minutes: int = 60


class TickInterval(BaseModel):
    interval_seconds: float = 2.0


class SimulationConfig(BaseModel):
    """Legacy MIMIC replay start (maps to mimic-replay plugin)."""

    subject_ids: list[int]
    start_time: str
    tick_minutes: int = 60
    tick_interval: float = 2.0
    max_ticks: Optional[int] = None


class PluginStartRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)
    tick_minutes: int = 15
    tick_interval: float = 2.0
    max_ticks: Optional[int] = None
    start_time: Optional[str] = None


class PluginConfigureRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global clock, adapter_manager
    logger.info("Starting Producer Service (adapter mode)...")
    clock = SimulationClock(start_time="2116-06-26 18:00:00", tick_minutes=60)
    adapter_manager = AdapterManager()
    adapter_manager.set_clock(clock)

    yield

    logger.info("Shutting down Producer Service...")
    if adapter_manager:
        adapter_manager.shutdown()
    logger.info("Producer Service shutdown complete")


app = FastAPI(
    title="Sepsense Producer Service",
    description="Kafka producers via pluggable data source adapters",
    version="2.0.0",
    lifespan=lifespan,
)


@app.get("/clock/status")
async def get_clock_status():
    if not clock:
        raise HTTPException(status_code=500, detail="Clock not initialized")
    return clock.get_status()


@app.post("/clock/reset")
async def reset_clock(config: ClockConfig):
    if not clock:
        raise HTTPException(status_code=500, detail="Clock not initialized")
    from datetime import timedelta

    clock.reset(config.start_time)
    clock.tick_size = timedelta(minutes=config.tick_minutes)
    return clock.get_status()


@app.post("/clock/tick")
async def manual_tick():
    if not clock:
        raise HTTPException(status_code=500, detail="Clock not initialized")
    new_window = clock.tick()
    return {
        "window_start": new_window[0].strftime("%Y-%m-%d %H:%M:%S"),
        "window_end": new_window[1].strftime("%Y-%m-%d %H:%M:%S"),
    }


# ============================================================================
# LEGACY PRODUCER ENDPOINTS (mimic-replay)
# ============================================================================


@app.post("/start")
async def start_producer(config: SimulationConfig):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    try:
        plugin_config = {
            "subject_ids": config.subject_ids,
            "start_time": config.start_time,
        }
        adapter_manager.start_plugin(
            "mimic-replay",
            plugin_config,
            tick_interval=config.tick_interval,
            max_ticks=config.max_ticks,
            tick_minutes=config.tick_minutes,
        )
        return {
            "status": "running",
            "config": config.model_dump(),
            "active_plugin_id": "mimic-replay",
            "clock_status": clock.get_status(),
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to start mimic-replay")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/stop")
async def stop_producer():
    if not adapter_manager:
        return {"message": "Not initialized", "status": "stopped"}
    return adapter_manager.stop_plugin()


@app.get("/status")
async def get_producer_status():
    if not adapter_manager:
        return {"status": "stopped", "running": False}
    return adapter_manager.simulation_status_compat()


# ============================================================================
# PLUGIN API
# ============================================================================


@app.get("/api/plugins")
async def list_plugins():
    if not adapter_manager:
        return {"plugins": []}
    return {"plugins": adapter_manager.list_plugins()}


@app.get("/api/plugins/{plugin_id}/status")
async def plugin_status(plugin_id: str):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    try:
        return adapter_manager.get_status(plugin_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/plugins/{plugin_id}/configure")
async def plugin_configure(plugin_id: str, body: PluginConfigureRequest):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    try:
        return adapter_manager.configure(plugin_id, body.config)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/plugins/{plugin_id}/start")
async def plugin_start(plugin_id: str, body: PluginStartRequest):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    config = dict(body.config)
    if body.start_time:
        config.setdefault("start_time", body.start_time)
    try:
        return adapter_manager.start_plugin(
            plugin_id,
            config,
            tick_interval=body.tick_interval,
            max_ticks=body.max_ticks,
            tick_minutes=body.tick_minutes,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/plugins/{plugin_id}/stop")
async def plugin_stop(plugin_id: str):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    return adapter_manager.stop_plugin(plugin_id)


@app.post("/api/plugins/{plugin_id}/pause")
async def plugin_pause(plugin_id: str):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    return adapter_manager.pause_plugin(plugin_id)


@app.post("/api/plugins/{plugin_id}/resume")
async def plugin_resume(plugin_id: str):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    return adapter_manager.resume_plugin(plugin_id)


@app.post("/api/plugins/{plugin_id}/reset")
async def plugin_reset(plugin_id: str, body: PluginStartRequest):
    if not adapter_manager:
        raise HTTPException(status_code=500, detail="Adapter manager not ready")
    config = dict(body.config)
    if body.start_time:
        config.setdefault("start_time", body.start_time)
    return adapter_manager.reset_plugin(
        plugin_id,
        config,
    )


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "producer", "mode": "adapters"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=9001)