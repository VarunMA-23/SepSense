"""
Encoder Simulator — SepDreamer AFI + RSSM World Model integration for SepSense.

Runs alongside the existing SepsisAgent GRU WorldModelService and produces
identical Pydantic output contracts (WorldModelStatus, TrajectoryResult,
SimulationResult) so the API, SSE, Clinical Copilot, and Frontend UI can
compare or switch between both simulators seamlessly.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import pickle
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

import numpy as np
import torch

from .encoder_config import encoder_simulator_active
from .deterioration import analyse_trajectory
from .patient_state import WorldModelStateStore
from .safety import MANDATORY_DISCLAIMER, validate_simulation_request, validate_trajectory_request
from .schemas import (
    ClinicalObservation,
    InputQualityReport,
    PredictedStep,
    ScenarioComparison,
    SimulationRequest,
    SimulationResult,
    StaticFeatures,
    TrajectoryRequest,
    TrajectoryResult,
    WorldModelStatus,
)

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SEPDREAMER_ROOT = _REPO_ROOT / "SepDreamer-main"

# Map SepSense ClinicalObservation fields -> SepDreamer STATE_COLUMNS
SEPSENSE_TO_SEPDREAMER: Dict[str, str] = {
    "heart_rate": "HR",
    "sbp": "SysBP",
    "dbp": "DiaBP",
    "map": "MeanBP",
    "resp_rate": "RR",
    "spo2": "SpO2",
    "temperature": "Temp_C",
    "gcs_total": "GCS",
    "paco2": "paCO2",
    "bilirubin": "Total_bili",
    "creatinine": "Creatinine",
    "platelets": "Platelets_count",
    "lactate": "Arterial_lactate",
}


_AS_IS_COLS = ["gender", "mechvent", "readmission"]
_NORM_COLS = [
    "age", "Weight_kg", "GCS", "HR", "SysBP", "MeanBP", "DiaBP", "RR", "Temp_C", "FiO2_1",
    "Magnesium", "Calcium", "WBC_count", "Platelets_count", "PTT", "PT", "Arterial_pH",
    "paO2", "paCO2", "Arterial_BE", "SOFA", "SIRS", "Shock_Index", "PaO2_FiO2",
    "elixhauser", "CO2_mEqL", "Ionised_Ca", "bloc",
]
_LOG_NORM_COLS = [
    "SpO2", "BUN", "Creatinine", "SGOT", "SGPT", "Total_bili",
    "INR", "urine_output", "Arterial_lactate",
]
_SCALED_COLS = _NORM_COLS + _LOG_NORM_COLS  # 37 cols matching StandardScaler


def _find_latest_sepdreamer_checkpoint() -> Optional[Path]:
    env_ckpt = os.environ.get("SEPSENSE_ENCODER_SIMULATOR_CKPT")
    if env_ckpt:
        p = Path(env_ckpt).expanduser()
        return p if p.is_absolute() else (_REPO_ROOT / p)

    logs_dir = _SEPDREAMER_ROOT / "logs"
    if not logs_dir.exists():
        return None
    candidates = sorted(
        logs_dir.rglob("wm_*.pt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _find_sepdreamer_dataset_dir() -> Path:
    env_dir = os.environ.get("SEPSENSE_ENCODER_SIMULATOR_DATA")
    if env_dir:
        p = Path(env_dir).expanduser()
        return p if p.is_absolute() else (_REPO_ROOT / p)
    return _SEPDREAMER_ROOT / "data" / "meddreamer_dataset" / "mimic"


class EncoderSimulatorService:
    """
    SepDreamer AFI-Encoder + RSSM World Model simulator.

    Shares live patient observations from WorldModelService's state store (when
    attached) or accepts explicit observation_history in API requests.
    """

    def __init__(self, shared_state_store: Optional[WorldModelStateStore] = None):
        self._state_store = shared_state_store or WorldModelStateStore(ttl_hours=24.0)
        self._wm: Any = None
        self._config: Any = None
        self._feature_cols: List[str] = []
        self._scaler: Any = None
        self._ckpt_path: Optional[Path] = None
        self._init_error: Optional[str] = None
        self._sim_cache: OrderedDict[str, SimulationResult] = OrderedDict()
        self._init_lock = asyncio.Lock()
        self._init_attempted = False
        self._init_in_progress = False
        self._sim_lock = asyncio.Lock()

    @property
    def is_available(self) -> bool:
        return self._wm is not None and len(self._feature_cols) > 0

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _coerce_utc(ts: datetime) -> datetime:
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)

    async def ensure_initialized(self) -> None:
        """Load weights on first use (single flight; safe for startup + simulate)."""
        if not encoder_simulator_active():
            return
        if self.is_available:
            return
        async with self._init_lock:
            if self.is_available:
                return
            if self._init_attempted:
                return
            self._init_in_progress = True
            try:
                logger.info("Loading SepDreamer Encoder Simulator (wm_*.pt)…")
                await asyncio.to_thread(self._load_sync)
            except asyncio.CancelledError:
                logger.info(
                    "SepDreamer load interrupted (client disconnect); safe to retry on next Run"
                )
                raise
            except Exception as exc:
                self._init_attempted = True
                self._init_error = str(exc)
                logger.warning("EncoderSimulatorService unavailable: %s", exc)
            finally:
                self._init_in_progress = False

    async def initialize(self) -> None:
        """Load SepDreamer AFI + RSSM checkpoint and normalization stats."""
        await self.ensure_initialized()

    def _load_sync(self) -> None:
        ckpt_path = _find_latest_sepdreamer_checkpoint()
        if not ckpt_path or not ckpt_path.exists():
            raise FileNotFoundError(
                "No SepDreamer World Model checkpoint (wm_*.pt) found under SepDreamer-main/logs."
            )

        data_dir = _find_sepdreamer_dataset_dir()
        col_path = data_dir / "column_config.pkl"
        norm_path = data_dir / "normalization.pkl"
        if not col_path.exists() or not norm_path.exists():
            raise FileNotFoundError(
                f"Missing SepDreamer dataset metadata in {data_dir} (column_config.pkl / normalization.pkl)."
            )

        with open(col_path, "rb") as f:
            col_cfg = pickle.load(f)
        with open(norm_path, "rb") as f:
            norm_cfg = pickle.load(f)

        self._feature_cols = list(col_cfg["feature_cols"])
        self._scaler = norm_cfg.get("scaler")

        sd_str = str(_SEPDREAMER_ROOT)
        if sd_str not in sys.path:
            sys.path.insert(0, sd_str)

        import importlib
        import types
        import ruamel.yaml as yaml

        try:
            importlib.import_module("torch.utils.tensorboard")
        except ImportError:
            tb_stub = types.ModuleType("torch.utils.tensorboard")
            tb_stub.SummaryWriter = object
            sys.modules["torch.utils.tensorboard"] = tb_stub

        from src.meddreamer.models.models import WorldModel
        from types import SimpleNamespace

        yaml_parser = yaml.YAML(typ="safe", pure=True)
        with open(_SEPDREAMER_ROOT / "src" / "meddreamer" / "configs.yaml", "r") as f:
            all_cfgs = yaml_parser.load(f)
        defaults = dict(all_cfgs["defaults"])
        defaults["device"] = "cpu"
        defaults["num_features"] = len(self._feature_cols)
        defaults["num_actions"] = int(col_cfg.get("num_actions", 25))
        cfg = SimpleNamespace(**defaults)

        wm = WorldModel(cfg).to("cpu")
        ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
        state_dict = ckpt["state_dict"] if isinstance(ckpt, dict) and "state_dict" in ckpt else ckpt

        wm_keys = set(wm.state_dict().keys())
        filtered = {k: v for k, v in state_dict.items() if k in wm_keys}
        wm.load_state_dict(filtered, strict=False)
        wm.eval()

        self._wm = wm
        self._config = cfg
        self._ckpt_path = ckpt_path
        self._init_error = None
        logger.info(
            "✅ EncoderSimulatorService loaded %s (%d features)",
            ckpt_path.name,
            len(self._feature_cols),
        )

    def _build_quality_report(self, history: List[ClinicalObservation]) -> InputQualityReport:
        if not history:
            return InputQualityReport(
                available_features=[],
                missing_features=list(SEPSENSE_TO_SEPDREAMER.keys()),
                missing_fraction=1.0,
                observation_count=0,
                oldest_observation_hours_ago=None,
                most_recent_observation_hours_ago=None,
                warnings=["No observations available yet."],
                inference_viable=False,
            )
        latest = history[-1]
        avail = [k for k in SEPSENSE_TO_SEPDREAMER if getattr(latest, k, None) is not None]
        missing = [k for k in SEPSENSE_TO_SEPDREAMER if k not in avail]
        denom = len(SEPSENSE_TO_SEPDREAMER)
        missing_frac = round(1.0 - (len(avail) / denom), 3)
        missing_frac = float(min(1.0, max(0.0, missing_frac)))
        now = self._utc_now()
        oldest_hrs = round(
            max(0.0, (now - self._coerce_utc(history[0].timestamp)).total_seconds() / 3600.0),
            2,
        )
        recent_hrs = round(
            max(0.0, (now - self._coerce_utc(latest.timestamp)).total_seconds() / 3600.0),
            2,
        )
        return InputQualityReport(
            available_features=avail,
            missing_features=missing,
            missing_fraction=missing_frac,
            observation_count=len(history),
            oldest_observation_hours_ago=oldest_hrs,
            most_recent_observation_hours_ago=recent_hrs,
            warnings=[
                f"SepDreamer AFI Encoder Simulator ({self._ckpt_path.name if self._ckpt_path else 'wm'})"
            ],
            inference_viable=len(history) > 0,
        )

    def get_status(self, patient_id: str) -> WorldModelStatus:
        warnings: List[str] = []
        state = self._state_store.get(patient_id)
        obs_count = state.observation_count if state else 0
        last_obs = state.history[-1].timestamp if state and state.history else None

        if self._init_in_progress:
            warnings.append("Loading SepDreamer weights (CPU-heavy; may take 1–3 minutes on Mac)…")
        elif not self.is_available:
            if self._init_error:
                warnings.append(self._init_error)
            else:
                warnings.append(
                    "SepDreamer weights not loaded yet (loads on first Run simulation)."
                )
            history = (
                [e.raw_obs for e in list(state.history)[-12:]]
                if state and state.history
                else []
            )
            quality = self._build_quality_report(history) if history else None
            return WorldModelStatus(
                patient_id=patient_id,
                model_available=False,
                state_checkpoint_exists=state is not None,
                observation_count=obs_count,
                last_observation_at=last_obs,
                missing_fraction=quality.missing_fraction if quality else None,
                data_class=state.stream_data_class if state else None,
                input_quality=quality,
                warnings=warnings,
            )

        state = self._state_store.get(patient_id)
        obs_count = state.observation_count if state else 0
        last_obs = state.history[-1].timestamp if state and state.history else None
        history = (
            [e.raw_obs for e in list(state.history)[-12:]]
            if state and state.history
            else []
        )
        quality = self._build_quality_report(history) if history else None

        return WorldModelStatus(
            patient_id=patient_id,
            model_available=True,
            state_checkpoint_exists=state is not None,
            observation_count=obs_count,
            last_observation_at=last_obs,
            missing_fraction=quality.missing_fraction if quality else None,
            data_class=state.stream_data_class if state else None,
            input_quality=quality,
            last_simulation_id=state.last_simulation_id if state else None,
            last_prediction_at=state.last_prediction_at if state else None,
            warnings=warnings,
        )

    async def predict_trajectory(self, request: TrajectoryRequest) -> TrajectoryResult:
        if not self.is_available:
            raise RuntimeError(self._init_error or "Encoder Simulator not available")
        validate_trajectory_request(request)
        sim_req = SimulationRequest(
            patient_id=request.patient_id,
            static_features=request.static_features,
            observation_history=request.observation_history,
            scenarios=[request.scenario],
            horizon_steps=request.horizon_steps,
        )
        res = await self.run_simulation(sim_req)
        return res.trajectories[0]

    async def run_simulation(self, request: SimulationRequest) -> SimulationResult:
        if not self.is_available:
            raise RuntimeError(self._init_error or "Encoder Simulator not available")

        history = list(request.observation_history)
        if not history:
            state = self._state_store.get(request.patient_id)
            if state and state.history:
                history = [entry.raw_obs for entry in list(state.history)[-12:]]
                request = request.model_copy(update={"observation_history": history})

        validate_simulation_request(request)
        async with self._sim_lock:
            logger.info(
                "Encoder simulate start: patient=%s scenarios=%d horizon=%d",
                request.patient_id,
                len(request.scenarios),
                request.horizon_steps,
            )
            t0 = time.monotonic()
            try:
                result = await asyncio.to_thread(self._run_simulation_sync, request)
            finally:
                logger.info(
                    "Encoder simulate done: patient=%s in %.1fs",
                    request.patient_id,
                    time.monotonic() - t0,
                )
            return result

    def _encode_history(
        self,
        history: List[ClinicalObservation],
        static: StaticFeatures,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Build [1, T, D] normalized features and [1, T, D] time-delta tensors."""
        D = len(self._feature_cols)
        T = len(history)
        col_idx = {c: i for i, c in enumerate(self._feature_cols)}

        # Start from normalized zeros (missing = training mean in z-space)
        norm_mat = np.zeros((T, D), dtype=np.float32)
        delta_mat = np.zeros((T, D), dtype=np.float32)
        last_seen: Dict[int, datetime] = {}

        scaler_idx = {c: i for i, c in enumerate(_SCALED_COLS)}
        log_set = set(_LOG_NORM_COLS)

        def _scale_val(col_name: str, raw_val: float) -> float:
            if col_name in _AS_IS_COLS:
                return float(raw_val) - 0.5
            if self._scaler is not None and col_name in scaler_idx:
                s_i = scaler_idx[col_name]
                v = float(np.log(0.1 + max(0.0, raw_val))) if col_name in log_set else float(raw_val)
                mean = float(self._scaler.mean_[s_i])
                scale = float(self._scaler.scale_[s_i]) or 1.0
                return (v - mean) / scale
            return float(raw_val)

        for t, obs in enumerate(history):
            if "age" in col_idx and static.age is not None:
                norm_mat[t, col_idx["age"]] = _scale_val("age", float(static.age))
            if "gender" in col_idx and static.gender is not None:
                g = 1.0 if str(static.gender).upper().startswith("M") else 0.0
                norm_mat[t, col_idx["gender"]] = _scale_val("gender", g)
            if "bloc" in col_idx:
                norm_mat[t, col_idx["bloc"]] = _scale_val("bloc", float(t))

            for src_key, dst_col in SEPSENSE_TO_SEPDREAMER.items():
                val = getattr(obs, src_key, None)
                if dst_col in col_idx:
                    idx = col_idx[dst_col]
                    if val is not None:
                        norm_mat[t, idx] = _scale_val(dst_col, float(val))
                        last_seen[idx] = obs.timestamp
                        delta_mat[t, idx] = 0.0
                    elif idx in last_seen:
                        hrs = max(0.0, (obs.timestamp - last_seen[idx]).total_seconds() / 3600.0)
                        delta_mat[t, idx] = min(hrs, 72.0)
                    else:
                        delta_mat[t, idx] = 24.0

        norm_mat = np.nan_to_num(norm_mat, nan=0.0, posinf=5.0, neginf=-5.0)
        return (
            torch.from_numpy(norm_mat).unsqueeze(0),
            torch.from_numpy(delta_mat).unsqueeze(0),
        )

    def _denormalize_step(self, vec: np.ndarray) -> Dict[str, Optional[float]]:
        col_idx = {c: i for i, c in enumerate(self._feature_cols)}
        scaler_idx = {c: i for i, c in enumerate(_SCALED_COLS)}
        log_set = set(_LOG_NORM_COLS)

        out: Dict[str, Optional[float]] = {}
        for src_key, dst_col in SEPSENSE_TO_SEPDREAMER.items():
            if dst_col not in col_idx:
                continue
            z_val = float(vec[col_idx[dst_col]])
            if self._scaler is not None and dst_col in scaler_idx:
                s_i = scaler_idx[dst_col]
                mean = float(self._scaler.mean_[s_i])
                scale = float(self._scaler.scale_[s_i]) or 1.0
                unscaled = z_val * scale + mean
                val = float(max(0.0, np.exp(unscaled) - 0.1)) if dst_col in log_set else unscaled
            else:
                val = z_val
            if np.isfinite(val):
                out[src_key] = round(val, 2)
        return out

    @torch.no_grad()
    def _run_simulation_sync(self, request: SimulationRequest) -> SimulationResult:
        history = request.observation_history
        x_seq, delta_seq = self._encode_history(history, request.static_features)
        B, T, _ = x_seq.shape

        state = None
        action_zero = torch.zeros((B, self._config.num_actions), dtype=torch.float32)
        for t in range(T):
            embed = self._wm.encoder(x_seq[:, t, :], delta_seq[:, t, :])
            is_first = torch.ones((B,), dtype=torch.bool) if t == 0 else torch.zeros((B,), dtype=torch.bool)
            post, _ = self._wm.dynamics.obs_step(state, action_zero, embed, is_first)
            state = post

        quality = self._build_quality_report(history)
        hist_dicts = [
            {
                "timestamp": obs.timestamp.isoformat(),
                "heart_rate": obs.heart_rate,
                "meanbp": obs.map,
                "sysbp": obs.sbp,
                "resp_rate": obs.resp_rate,
                "spo2": obs.spo2,
                "temp_c": obs.temperature,
                "lactate": obs.lactate,
                "creatinine": obs.creatinine,
            }
            for obs in history
        ]

        trajectories: List[TrajectoryResult] = []
        for scenario in request.scenarios:
            action_id = scenario.vasopressor_level * 5 + scenario.iv_fluid_level
            action_oh = torch.zeros((B, self._config.num_actions), dtype=torch.float32)
            action_oh[0, min(action_id, self._config.num_actions - 1)] = 1.0

            cur_state = {k: v.clone() if torch.is_tensor(v) else v for k, v in state.items()}
            steps: List[PredictedStep] = []
            cont_probs: List[float] = []

            for s_idx in range(1, request.horizon_steps + 1):
                cur_state = self._wm.dynamics.img_step(cur_state, action_oh)
                feat = self._wm.dynamics.get_feat(cur_state)

                dec_dist = self._wm.heads["decoder"](feat)
                dec_vec = dec_dist["features"].mode()[0].cpu().numpy()
                clinical_vals = self._denormalize_step(dec_vec)

                cont_dist = self._wm.heads["cont"](feat)
                cont_p = float(torch.clamp(cont_dist.mean, 0.0, 1.0).item())
                cont_probs.append(cont_p)
                step_risk = round(float(np.clip(1.0 - cont_p, 0.0, 1.0)), 4)

                steps.append(
                    PredictedStep(
                        step_index=s_idx,
                        hours_ahead=float(s_idx * 4),
                        heart_rate=clinical_vals.get("heart_rate"),
                        meanbp=clinical_vals.get("map"),
                        sysbp=clinical_vals.get("sbp"),
                        resp_rate=clinical_vals.get("resp_rate"),
                        spo2=clinical_vals.get("spo2"),
                        lactate=clinical_vals.get("lactate"),
                        creatinine=clinical_vals.get("creatinine"),
                        platelet=clinical_vals.get("platelets"),
                        bilirubin_total=clinical_vals.get("bilirubin"),
                        temp_c=clinical_vals.get("temperature"),
                        ventilation_probability=step_risk,
                    )
                )

            mort_prob = round(float(np.clip(1.0 - float(np.mean(cont_probs)), 0.0, 1.0)), 4)
            traj = TrajectoryResult(
                patient_id=request.patient_id,
                scenario=scenario,
                horizon_steps=request.horizon_steps,
                historical_observations=hist_dicts,
                predicted_steps=steps,
                predicted_outcome="death" if mort_prob >= 0.5 else "release",
                predicted_mortality_probability=mort_prob,
                input_quality=quality,
                model_version=f"SepDreamer-AFI-{self._ckpt_path.stem if self._ckpt_path else 'wm'}",
                is_simulated=True,
            )
            signals, overall_risk = analyse_trajectory(traj, adapter=None)
            traj.deterioration_signals = signals
            traj.overall_deterioration_risk = overall_risk
            trajectories.append(traj)

        comparisons: List[ScenarioComparison] = []
        base_traj = next((t for t in trajectories if t.scenario.name == "baseline"), trajectories[0])
        base_last = base_traj.predicted_steps[-1]
        base_mort = base_traj.predicted_mortality_probability or 0.0
        for traj in trajectories:
            last = traj.predicted_steps[-1]
            mort = traj.predicted_mortality_probability or 0.0
            d_mort = round(mort - base_mort, 4)
            rel = "better" if d_mort < -0.02 else "worse" if d_mort > 0.02 else "similar"
            comparisons.append(
                ScenarioComparison(
                    scenario_name=traj.scenario.name,
                    baseline_name=base_traj.scenario.name,
                    delta_meanbp=(
                        round(last.meanbp - base_last.meanbp, 2)
                        if last.meanbp is not None and base_last.meanbp is not None
                        else None
                    ),
                    delta_heart_rate=(
                        round(last.heart_rate - base_last.heart_rate, 2)
                        if last.heart_rate is not None and base_last.heart_rate is not None
                        else None
                    ),
                    delta_lactate=(
                        round(last.lactate - base_last.lactate, 2)
                        if last.lactate is not None and base_last.lactate is not None
                        else None
                    ),
                    delta_mortality_prob=d_mort,
                    relative_improvement=rel,
                    summary=f"{traj.scenario.name}: risk {traj.overall_deterioration_risk}, mortality est. {mort:.1%}",
                )
            )

        sim_id = f"encsim_{uuid4().hex[:10]}"
        result = SimulationResult(
            simulation_id=sim_id,
            patient_id=request.patient_id,
            horizon_steps=request.horizon_steps,
            trajectories=trajectories,
            comparisons=comparisons,
            input_quality=quality,
            model_version=f"SepDreamer-AFI-{self._ckpt_path.stem if self._ckpt_path else 'wm'}",
            is_simulated=True,
            safety_warnings=[MANDATORY_DISCLAIMER],
        )
        self._sim_cache[sim_id] = result
        if len(self._sim_cache) > 50:
            self._sim_cache.popitem(last=False)
        return result

    def get_simulation(self, simulation_id: str) -> Optional[SimulationResult]:
        return self._sim_cache.get(simulation_id)
