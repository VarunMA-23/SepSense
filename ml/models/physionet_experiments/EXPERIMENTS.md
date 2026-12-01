# PhysioNet Sepsis Model Experiments

Generated: 2026-11-28T23:11:43

## Objective

Compare the original baseline against XGBoost, LightGBM, and CatBoost under the same split, calibration, and alert-budget protocol.

## Protocol

- Dataset: `C:\Users\91888\Desktop\Sepsis\Sepsense\archive\Dataset.csv`
- Target: `sepsis onset within next 6 hours, pre-onset rows only`
- Split: `patient-group train/validation/test 60/20/20`
- Features: `130`
- Training negatives: `905,811`
- Calibration: isotonic regression fitted on validation probabilities
- Alert budget: one alert per patient-day, target <= 5% false-alert patient-days
- Test set was not used for early stopping, calibration, or threshold selection.
- Library versions: XGBoost `3.1.2`, LightGBM `4.7.0`, CatBoost `1.2.10`

## Progress

| Model | Status | ROC-AUC | AP | Brier | ECE | Precision | Recall | F1 | Patient sensitivity | Patient false-alert rate | False-alert day rate | Threshold | Best iter | Elapsed (s) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline_original | completed | 0.8113 | 0.0533 | 0.0089 | 0.0001 | 0.0843 | 0.3162 | 0.1332 | 0.3852 | 0.0171 | 0.0385 | 0.0606 | 48 | 7.9 |
| xgb_full | completed | 0.7995 | 0.0475 | 0.0089 | 0.0001 | 0.0816 | 0.2146 | 0.1182 | 0.3154 | 0.0107 | 0.0296 | 0.0776 | 13 | 38.4 |
| lgbm_full | completed | 0.7747 | 0.0404 | 0.0089 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.5000 | 1 | 17.7 |
| catboost_full | completed | 0.8064 | 0.0490 | 0.0089 | 0.0002 | 0.0766 | 0.2904 | 0.1213 | 0.3513 | 0.0118 | 0.0362 | 0.0573 | 49 | 232.6 |

## Alert-budget thresholds from validation

| Model | Budget 2% | Budget 5% | Budget 10% |
|---|---:|---:|---:|
| baseline_original | 0.0890 / 0.098 / 0.007 | 0.0606 / 0.353 / 0.040 | 0.0360 / 0.509 / 0.094 |
| xgb_full | 0.0783 / 0.192 / 0.014 | 0.0776 / 0.299 / 0.031 | 0.0335 / 0.459 / 0.084 |
| lgbm_full | 0.5000 / 0.000 / 0.000 | 0.5000 / 0.000 / 0.000 | 0.0648 / 0.385 / 0.070 |
| catboost_full | 0.0856 / 0.240 / 0.018 | 0.0573 / 0.351 / 0.038 | 0.0345 / 0.477 / 0.091 |

Each cell is `threshold / validation patient sensitivity / validation false-alert day rate`; `*` means the budget was not met.

## Per-model details

### baseline_original

- Best iteration: `48`
- Raw validation Brier: `0.1277`
- Calibrated validation Brier: `0.0089`
- Raw validation ECE: `0.3013`
- Calibrated validation ECE: `0.0000`
- Test confusion matrix: TN `292449`, FP `9598`, FN `1912`, TP `884`
- Patient-level: `{"positive_patients": 501, "negative_patients": 7481, "patient_sensitivity": 0.3852295409181637, "patient_false_alert_rate": 0.01711001203047721, "alert_hours_per_positive_patient": 16.810379241516966, "alert_hours_per_negative_patient": 0.2753642561154926, "false_alert_day_rate": 0.03848867791391366}`
- Lead time: `{"detected_positive_patients": 172, "median_lead_hours": 6.0, "min_lead_hours": 1.0, "max_lead_hours": 6.0}`

### xgb_full

- Best iteration: `13`
- Raw validation Brier: `0.1788`
- Calibrated validation Brier: `0.0090`
- Raw validation ECE: `0.4043`
- Calibrated validation ECE: `0.0000`
- Test confusion matrix: TN `295291`, FP `6756`, FN `2196`, TP `600`
- Patient-level: `{"positive_patients": 501, "negative_patients": 7481, "patient_sensitivity": 0.3153692614770459, "patient_false_alert_rate": 0.010693757519048256, "alert_hours_per_positive_patient": 12.395209580838323, "alert_hours_per_negative_patient": 0.15318807646036625, "false_alert_day_rate": 0.029572134197190326}`
- Lead time: `{"detected_positive_patients": 125, "median_lead_hours": 6.0, "min_lead_hours": 1.0, "max_lead_hours": 6.0}`

### lgbm_full

- Best iteration: `1`
- Raw validation Brier: `0.0318`
- Calibrated validation Brier: `0.0090`
- Raw validation ECE: `0.0924`
- Calibrated validation ECE: `0.0000`
- Test confusion matrix: TN `302047`, FP `0`, FN `2796`, TP `0`
- Patient-level: `{"positive_patients": 501, "negative_patients": 7481, "patient_sensitivity": 0.0, "patient_false_alert_rate": 0.0, "alert_hours_per_positive_patient": 0.0, "alert_hours_per_negative_patient": 0.0, "false_alert_day_rate": 0.0}`
- Lead time: `{"detected_positive_patients": 0, "median_lead_hours": null, "min_lead_hours": null, "max_lead_hours": null}`

### catboost_full

- Best iteration: `49`
- Raw validation Brier: `0.1503`
- Calibrated validation Brier: `0.0089`
- Raw validation ECE: `0.3464`
- Calibrated validation ECE: `0.0000`
- Test confusion matrix: TN `292265`, FP `9782`, FN `1984`, TP `812`
- Patient-level: `{"positive_patients": 501, "negative_patients": 7481, "patient_sensitivity": 0.35129740518962077, "patient_false_alert_rate": 0.011763133270953081, "alert_hours_per_positive_patient": 16.910179640718564, "alert_hours_per_negative_patient": 0.283651918192755, "false_alert_day_rate": 0.036179357239078835}`
- Lead time: `{"detected_positive_patients": 158, "median_lead_hours": 6.0, "min_lead_hours": 1.0, "max_lead_hours": 6.0}`

## Current interpretation

- Highest AP: `baseline_original` with `0.0533`.
- Highest patient sensitivity at the 5% alert budget: `baseline_original` with `0.3852`.
- Compare AP, patient sensitivity, and false-alert day rate together; ROC-AUC alone is not sufficient.

## Conclusions

- The original 10:1 undersampled XGBoost remains the strongest model under this shared protocol.
- Training with all negatives did not improve AP or patient-level sensitivity for XGBoost or CatBoost.
- CatBoost was the best full-negative model but still below the original baseline.
- LightGBM stopped after 1 tree and had no useful threshold at the 5% alert budget.
- Isotonic calibration greatly improved Brier score and ECE, but calibration alone did not improve ranking metrics.

## Next steps

1. Tune the winning algorithm with randomized search on validation only.
2. Add clinical trend features and rerun the same benchmark.
3. Run feature ablations for time/unit and missingness-count features.
4. Validate externally on a different dataset before clinical deployment.
