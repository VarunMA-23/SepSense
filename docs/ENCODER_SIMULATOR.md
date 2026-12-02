# Encoder Simulator (SepDreamer AFI + RSSM)

SepSense integrates **Encoder Simulator**, a second predictive World Model engine built on **SepDreamer** (Adaptive Feature Integration `AFIEmbedding` + `RSSM` + `Decoder` + `MedR` / `Cont` heads), running alongside the existing `SepsisAgent` GRU World Model.

## Training Details

- **Training Scope:** **200 epochs only** (configured in `SepDreamer-main/src/meddreamer/configs.yaml` with `epochs: 200`, `eval_every: 100`, `log_every: 50`, `save_every: 100`, `device: 'cpu'`).
- **Dataset:** Extracted locally from `_data/mimic_demo.db` (140 ICU stays → **95 sepsis episodes** after preprocessing Steps 1–7) using `SepDreamer-main/src/data_extraction/extract_sqlite_demo.py`.
- **Note on Prototype Scope:** Because the model was trained for **200 epochs** on the 95-episode local demo database (`_data/mimic_demo.db`), it is intended for local pipeline demonstration and counterfactual UI comparison rather than clinical deployment.

## Environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `SEPSENSE_ENCODER_SIMULATOR_ENABLED` | `true` | `false` skips load at API startup (avoids macOS hangs after GRU load); weights load on first `/encoder-simulator/` request |
| `SEPSENSE_ENCODER_SIMULATOR_CKPT` | — | Override path to `wm_*.pt` |
| `SEPSENSE_ENCODER_SIMULATOR_DATA` | — | Override dir with `column_config.pkl` / `normalization.pkl` |

## Architecture & Integration

- **Backend Service:** `ml/world_model/encoder_simulator.py` (`EncoderSimulatorService`)
  - Loads `wm_*.pt` (e.g., `wm_200.pt`) from `SepDreamer-main/logs/` (or `SEPSENSE_ENCODER_SIMULATOR_CKPT`) and `normalization.pkl` / `column_config.pkl` from `SepDreamer-main/data/meddreamer_dataset/mimic/` (or `SEPSENSE_ENCODER_SIMULATOR_DATA`).
  - Shares live patient observations from `WorldModelService._state_store`.
  - Produces the same `WorldModelStatus`, `TrajectoryResult`, and `SimulationResult` schemas as the GRU World Model.
- **API Endpoints (`backend/api/world_model_routes.py`):**
  - `GET  /api/patients/{patient_id}/encoder-simulator/status`
  - `POST /api/patients/{patient_id}/encoder-simulator/predict`
  - `POST /api/patients/{patient_id}/encoder-simulator/simulate`
  - `GET  /api/patients/{patient_id}/encoder-simulator/simulations/{simulation_id}`
- **Frontend UI:**
  - Accessible via the **Encoder Simulator** tab in `PatientMonitorDetail.jsx` or the **GRU World Model | Encoder Simulator** switcher inside `WorldModelPanel.jsx`.
