# World Model Architecture

## Overview

SepSense integrates the pretrained SepsisAgent Clinical World Model to give clinicians a predictive intelligence layer alongside existing real-time sepsis detection. The World Model simulates possible future clinical trajectories and compares hypothetical intervention scenarios. It does not replace or modify the existing XGBoost pipeline.

---

## System Architecture

```
                    CLINICAL EVENTS
                           |
                           v
                      KAFKA STREAM
                           |
                           v
                   EXISTING BACKEND
                           |
             +-------------+-------------+
             |                           |
             v                           v
       EXISTING XGBOOST             PATIENT STATE
       SEPSIS PREDICTION          (WorldModelStateStore)
             |                           |
             v                           v
       CURRENT RISK              CLINICAL WORLD MODEL
       ALERTS → SSE                      |
                                 FeatureAdapter
                                         |
                              StateTransitionModel (GRU)
                                         |
                                 Multi-step Simulator
                                         |
                             CounterfactualEngine (N scenarios)
                                         |
                              DeteriorationAnalysis
                                         |
                              SafetyGuards + QualityReport
                                         |
                    +--------------------+----------------+
                    |                                     |
                    v                                     v
              EXISTING RAG                  New FastAPI Routes
              Recommendations               /api/patients/{id}/
                                            world-model/*
                                                 |
                                                 v
                                         Frontend SSE / REST
                                                 |
                                                 v
                                    PatientDetailPanel
                                    "Patient Future Intelligence" tab
```

---

## Component Descriptions

### `ml/world_model/config.py`
All constants derived directly from SepsisAgent's training configuration:
- 39 dynamic features (`DYNAMIC_COLS`), 38 observation masks (`MASK_COLS`)
- 3 static features (age, gender, Charlson index)
- 10-way action one-hot from 5×5 vasopressor × IV-fluid grid
- Scaler parameters for clip-then-standardize preprocessing
- Window sizes: 6 steps for the state model, 12 steps for the outcome model (1 step = 4 hours)

### `ml/world_model/feature_adapter.py`
Translates SepSense clinical data into World Model input tensors.

**Mapping table (SepSense → World Model):**

| SepSense field | World Model feature | Notes |
|---|---|---|
| `heart_rate` | `heart_rate` | Direct |
| `sbp` | `sysbp` | Direct |
| `dbp` | `diabp` | Direct |
| `map` | `meanbp` | Direct |
| `resp_rate` | `resp_rate` | Direct |
| `spo2` | `spo2` | Direct |
| `temperature` | `temp_c` | °C in both |
| `gcs` (composite) | `gcs_eye/verbal/motor` | Split by population ratio; warns |
| `paco2` | `paco2` | Direct |
| `bilirubin` | `bilirubin_total` | Direct |
| `creatinine` | `creatinine` | Direct |
| `platelets` | `platelet` | K/μL in both |
| — | 27 other features | Missing; mask=0; value=training mean |

**Missing-value handling:** Features absent from SepSense are filled with the training-distribution mean (which equals 0 in normalized space) and their observation mask is set to 0. The World Model was trained with the same missingness pattern from real ICU data, so this is the correct approach. It is not imputation — it is explicit acknowledgment of missingness via the binary mask.

**GCS handling:** If only the composite GCS score is available (SepSense's default), the adapter splits it into sub-scores using population-median ratios (eye:verbal:motor ≈ 2.9:2.6:4.9 / 10.4). A data-quality warning is attached to every prediction that uses this approximation.

### `ml/world_model/model_loader.py`
Singleton loader for the SepsisAgent pretrained checkpoints. Models are loaded once at application startup into a `WorldModelBundle` and reused for all inference. Loading is non-blocking (runs in a thread pool). A model load failure does not crash the monitoring pipeline.

Checkpoint files required (from `SepsisAgent-main/worldmodel/`):
- `state_model_log.pt` — GRU state-transition model
- `outcome.pt` — GRU 90-day mortality model
- `scaler_params_log.json` — normalization parameters
- `episode_feature_config.json` — feature lists and static scaler

### `ml/world_model/transition_model.py`
Single-step next-state prediction using `SepsisStateModel`.

Input: `(STATE_WINDOW_SIZE=6, 39)` obs + `(6, 38)` mask + `(3,)` static + `(6, 10)` action  
Output: `(39,)` predicted next state (normalized) + ventilation probability

Supports both stochastic (sample from Gaussian) and deterministic (mean only) modes. Counterfactual comparison uses deterministic mode to eliminate sampling noise from the comparison.

### `ml/world_model/outcome_model.py`
90-day mortality prediction using `OutcomeModel`.

Input: `(OUTCOME_WINDOW_SIZE=12, 39)` trajectory window  
Output: (outcome label, death probability [0,1])

### `ml/world_model/simulator.py`
Multi-step trajectory simulation loop:

```
real history (up to 12 steps)
        ↓
[step 1] state_model → predicted_state_T1 (mask = all ones)
        ↓
[step 2] state_model(history + T1) → predicted_state_T2
        ↓
        ... up to horizon_steps (max 12 = 48h)
        ↓
outcome_model(full window including predictions) → mortality probability
```

Predicted states use a full observation mask (all ones) because the model predicts a complete state vector — it has "observed" all features it predicted.

### `ml/world_model/counterfactual_engine.py`
Runs `simulate_trajectory` independently for each intervention scenario using the same real patient history. Computes delta metrics at the final step vs. the baseline scenario.

Default scenarios: baseline (0,0), fluids_only (0,2), vasopressors_only (2,0), combined (2,2).

Action encoding: `combined_id = vasopressor_level * 2 + floor(iv_fluid_level / 2)` → index into 10-way one-hot. All 5×5 combinations map into this 10-class space.

### `ml/world_model/deterioration.py`
Scans predicted trajectories for threshold crossings. Signals require `DETERIORATION_CONSECUTIVE_STEPS=2` consecutive deteriorating steps to avoid single-step noise artifacts. Thresholds are sourced from SOFA criteria and standard critical-care literature.

**This layer identifies patterns in model predictions. It does not establish clinical diagnoses.**

### `ml/world_model/safety.py`
Hard constraints enforced before every inference call:
- Action levels must be 0–4 (Pydantic also enforces this at schema level)
- Horizon must not exceed 12 steps (48h)
- Observation history must not be empty
- Mandatory disclaimer attached to every output

### `ml/world_model/service.py`
Async service facade used by the FastAPI routes. Runs all PyTorch inference in a thread pool via `asyncio.run_in_executor` so it never blocks the event loop. Maintains a per-patient `WorldModelStateStore` and an LRU simulation cache (50 entries).

---

## Data Flow for a Counterfactual Simulation

1. Frontend sends `POST /api/patients/{id}/world-model/simulate` with:
   - `observation_history`: list of recent clinical observations from SepSense
   - `static_features`: age, gender, Charlson index
   - `scenarios`: list of `{name, vasopressor_level, iv_fluid_level}`
   - `horizon_steps`: 1–12

2. `world_model_routes.py` validates the request, calls `service.run_simulation()`

3. `service.py` pushes each observation through `FeatureAdapter` into `WorldModelStateStore`

4. `counterfactual_engine.run_simulation()` calls `build_trajectory()` for each scenario

5. `trajectory_engine.build_trajectory()`:
   - Encodes the scenario action via `adapter.encode_action()`
   - Calls `simulate_trajectory()` from `simulator.py`
   - Denormalizes predicted steps back to clinical units
   - Calls `deterioration.analyse_trajectory()`

6. `simulator.simulate_trajectory()` runs the GRU loop for `horizon_steps` steps, then calls `predict_outcome()`

7. Results are assembled into `SimulationResult` with safety warnings and input quality report

8. Response returned to frontend; `WorldModelPanel` renders trajectory charts and comparisons

---

## Input/Output Schemas

See `ml/world_model/schemas.py` for the full Pydantic definitions.

Key output fields in `PredictedStep`:
- `heart_rate`, `meanbp`, `sysbp`, `resp_rate`, `spo2`, `temp_c` — predicted vitals (clinical units)
- `lactate`, `creatinine`, `platelet`, `bilirubin_total`, `pao2` — predicted labs (clinical units)
- `output_4hourly` — predicted urine output (always present but unreliable; SepSense never provides this as input)
- `ventilation_probability` — P(mechanical ventilation) from the state model's secondary head
- `observation_type` = "predicted" — always set; never "historical"

---

## Known Limitations and Incompatibilities

1. **~74% feature missingness**: SepSense's streaming pipeline supplies only ~10 of the 39 World Model dynamic features. The missing features are handled via observation masks, which is correct per the model's training, but predictions will be less precise than on full ICU data.

2. **FiO2 not available**: The respiratory sub-scores depend on the PaO2/FiO2 ratio. FiO2 is not in SepSense's streaming pipeline.

3. **GCS approximation**: SepSense records a composite GCS. The adapter splits it using population medians. This introduces minor inaccuracy in the neurological sub-score.

4. **Urine output never available**: `output_4hourly` is always marked missing. The renal SOFA component prediction will rely entirely on creatinine.

5. **No temporal alignment**: SepSense observations arrive at irregular intervals; the World Model assumes 4-hour steps. The adapter uses wall-clock time for display but does not resample observations to 4-hour intervals before inference.

6. **Research-grade model**: The SepsisAgent World Model was trained on MIMIC-IV retrospective data. It has not been prospectively validated for clinical use.

---

## Configuration

Set `SEPSENSE_WORLDMODEL_DIR` environment variable to override the default checkpoint location (`SepsisAgent-main/worldmodel/`).
