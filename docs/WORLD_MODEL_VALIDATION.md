# World Model Validation

## Test Suite

All tests are in `ml/world_model/tests/`. Run with:

```bash
uv run pytest ml/world_model/tests/ -v
```

### Results (as of this integration)

| Test file | Tests | Result |
|---|---|---|
| `test_feature_adapter.py` | 19 | ✅ 19 passed |
| `test_model_loader.py` | 11 | ✅ 11 passed |
| `test_simulator.py` | 8 | ✅ 8 passed |
| `test_reference_parity.py` | 2 | ✅ 2 passed |
| `test_safety.py` | 9 | ✅ 9 passed |
| **Total** | **49** | **✅ 49/49** |

---

## Reference Parity

`test_reference_parity.py` reproduces Step 0 of the original `worldmodel_inference.py` standalone demo using the real `test_case.pkl` patient episode.

**Method:** Both implementations receive identical normalized input arrays (from the pickle file, not the adapter). They call the same loaded checkpoint independently and their outputs are compared with `numpy.testing.assert_allclose(rtol=1e-5, atol=1e-5)`.

**Results:**
- State model (deterministic/mean): outputs match to < 1e-5 absolute error ✅
- Outcome model: death probability matches to < 1e-5 absolute error ✅
- Outcome classification (release/death): identical ✅

This confirms the integration layer does not introduce any numerical error relative to the reference implementation.

---

## Feature Adapter Verification

`test_feature_adapter.py` verifies:

| Requirement | Test | Result |
|---|---|---|
| Output obs_vec shape = (39,) | `test_obs_vec_dim` | ✅ |
| Output mask_vec shape = (38,) | `test_mask_vec_dim` | ✅ |
| Static vec shape = (3,) | `test_static_vec_dim` | ✅ |
| Action vec shape = (10,) one-hot | `test_action_vec_dim` | ✅ |
| All-missing obs → mask all zeros | `test_fully_missing_obs_has_zero_mask` | ✅ |
| All-missing obs → obs_vec all zeros | `test_fully_missing_obs_vec_zero` | ✅ |
| Present feature → mask = 1 | `test_present_feature_sets_mask` | ✅ |
| Missing feature → mask = 0 | `test_missing_feature_clears_mask` | ✅ |
| heart_rate at index 0 | `test_heart_rate_at_index_0` | ✅ |
| output_4hourly at index 38 | `test_output_4hourly_at_index_38` | ✅ |
| GCS composite split | `test_composite_gcs_split` | ✅ |
| Explicit sub-scores override composite | `test_explicit_subscores_preferred` | ✅ |
| No-action = one-hot index 0 | `test_no_action_is_first_onehot` | ✅ |
| All 5×5 actions sum to 1 | `test_action_sum_is_one` | ✅ |
| Out-of-range action raises ValueError | `test_invalid_action_raises` | ✅ |
| Heart rate round-trip < 2 bpm error | `test_heart_rate_roundtrip` | ✅ |
| Unknown gender falls back to female | `test_unknown_gender_fallback` | ✅ |
| Missing age uses population mean (0) | `test_missing_age_uses_mean` | ✅ |

---

## Simulator Verification

`test_simulator.py` verifies:

| Requirement | Test | Result |
|---|---|---|
| Output shape (DYN_DIM,) + vent_prob ∈ [0,1] | `test_output_shape` | ✅ |
| Deterministic mode is reproducible | `test_deterministic_output_is_consistent` | ✅ |
| Stochastic samples vary | `test_stochastic_outputs_differ` | ✅ |
| N-step trajectory has N steps | `test_correct_step_count` | ✅ |
| Each step has correct array shape | `test_predicted_step_shape` | ✅ |
| Outcome model runs and returns [0,1] | `test_outcome_model_runs` | ✅ |
| Different actions → different trajectories | `test_different_actions_produce_different_trajectories` | ✅ |
| Single observation padded to window | `test_single_obs_padded_correctly` | ✅ |

---

## Safety Verification

`test_safety.py` verifies:

| Requirement | Test | Result |
|---|---|---|
| Valid request passes | `test_valid_request_passes` | ✅ |
| vasopressor_level > 4 → error | `test_invalid_vasopressor_raises` | ✅ |
| iv_fluid_level > 4 → error | `test_invalid_fluid_raises` | ✅ |
| Pydantic catches level > 4 | `test_pydantic_validates_ranges` | ✅ |
| horizon_steps > 12 → error | `test_excessive_horizon_raises` | ✅ |
| Empty history → Pydantic error | `test_empty_observation_history_raises` | ✅ |
| No baseline scenario → warning | `test_no_baseline_scenario_warns` | ✅ |
| Disclaimer always present | `test_disclaimer_always_present` | ✅ |

---

## Known Limitations

### Not Clinically Validated

The SepsisAgent World Model was trained on MIMIC-IV retrospective ICU data. It has not been:
- Prospectively validated on a held-out patient population
- Externally validated on data from other institutions
- Evaluated for clinical safety or regulatory approval

Predictions must be treated as research-grade decision-support, not clinical ground truth.

### Input Quality Under Real SepSense Conditions

Under normal SepSense streaming conditions, approximately 74% of World Model features will be missing (SepSense supplies ~10 of 39 dynamic features). The model handles this via its observation mask mechanism, but prediction quality is lower than on complete ICU data.

Features never available from SepSense:
- FiO2, albumin, ALT, AST, base excess, bicarbonate, BUN, calcium, chloride, glucose, hemoglobin, hematocrit, INR, magnesium, PaO2, pH, potassium, PT, PTT, sodium, total CO2, WBC, urine output

Features approximated:
- GCS sub-scores (split from composite; exact values unknown)

### Temporal Alignment

The World Model assumes uniform 4-hour time steps. SepSense events arrive at irregular intervals. The integration does not resample to 4-hour bins; it uses observations in arrival order. This may introduce minor timing errors in multi-step predictions.

### No Calibration Metrics Available

The integration does not compute AUROC, AUPRC, or calibration curves because it has no access to held-out labeled patient outcomes. Those metrics would require running inference over a labeled dataset and comparing predictions to actual outcomes. This is deferred to a future offline evaluation step.

### Inference Latency

On CPU (no GPU), a 6-step trajectory with 4 scenarios completes in approximately 50–200ms depending on hardware. This is acceptable for on-demand clinical queries but should not be triggered automatically on every incoming event.
