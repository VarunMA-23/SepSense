"""
World Model worker process (no XGBoost in this interpreter).

Used when the API process has already loaded XGBoost: loading GRU checkpoints in the
same process can hang on macOS/Python 3.14. This worker only runs PyTorch inference.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("wm_worker")

_bundle = None
_adapter = None


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.floating, np.integer)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj


def _ensure_loaded(model_dir: str | None) -> None:
    global _bundle, _adapter
    if _bundle is not None:
        return
    from ml.world_model.model_loader import load_world_model
    from ml.world_model.feature_adapter import FeatureAdapter

    _bundle = load_world_model(model_dir)
    _adapter = FeatureAdapter(_bundle.scaler_params, _bundle.feature_config)
    logger.info("Worker World Model ready on %s", _bundle.device)


def _build_state(request):
    from ml.world_model.patient_state import WorldModelPatientState

    state = WorldModelPatientState(request.patient_id)
    static_vec, _ = _adapter.adapt_static(request.static_features)
    state.static_vec = static_vec
    for obs in request.observation_history:
        obs_vec, mask_vec, _ = _adapter.adapt_observation(obs)
        action_vec = _adapter.encode_action(
            request.scenario.vasopressor_level,
            request.scenario.iv_fluid_level,
        )
        state.push(
            timestamp=obs.timestamp,
            obs_vec=obs_vec,
            mask_vec=mask_vec,
            action_vec=action_vec,
            raw_obs=obs,
        )
    return state


def _handle(msg: dict) -> dict:
    from ml.world_model.schemas import TrajectoryRequest, SimulationRequest
    from ml.world_model.trajectory_engine import build_trajectory
    from ml.world_model.counterfactual_engine import run_simulation

    op = msg.get("op")
    model_dir = msg.get("model_dir")

    if op == "health":
        _ensure_loaded(model_dir)
        return {"ok": True, "device": str(_bundle.device)}

    if op == "predict":
        _ensure_loaded(model_dir)
        req = TrajectoryRequest.model_validate(msg["request"])
        state = _build_state(req)
        result = build_trajectory(
            bundle=_bundle,
            patient_state=state,
            scenario=req.scenario,
            adapter=_adapter,
            horizon_steps=req.horizon_steps,
            deterministic=True,
        )
        return {"result": _json_safe(result.model_dump())}

    if op == "simulate":
        _ensure_loaded(model_dir)
        req = SimulationRequest.model_validate(msg["request"])
        state = _build_state_from_sim(req)
        result = run_simulation(
            bundle=_bundle,
            patient_state=state,
            scenarios=req.scenarios,
            adapter=_adapter,
            horizon_steps=req.horizon_steps,
        )
        return {"result": _json_safe(result.model_dump())}

    return {"error": f"unknown op {op!r}"}


def _build_state_from_sim(req):
    from ml.world_model.patient_state import WorldModelPatientState

    state = WorldModelPatientState(req.patient_id)
    static_vec, _ = _adapter.adapt_static(req.static_features)
    state.static_vec = static_vec
    base = req.scenarios[0] if req.scenarios else None
    vaso = base.vasopressor_level if base else 0
    fluid = base.iv_fluid_level if base else 0
    for obs in req.observation_history:
        obs_vec, mask_vec, _ = _adapter.adapt_observation(obs)
        action_vec = _adapter.encode_action(vaso, fluid)
        state.push(
            timestamp=obs.timestamp,
            obs_vec=obs_vec,
            mask_vec=mask_vec,
            action_vec=action_vec,
            raw_obs=obs,
        )
    return state


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            out = _handle(msg)
        except Exception as exc:
            logger.exception("worker error")
            out = {"error": str(exc)}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()