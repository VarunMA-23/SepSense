# PhysioNet Feature Experiments

Generated: 2026-11-29T12:29:38

## Objective

Test whether time/unit/missingness-count features are carrying the signal, and whether clinical trend features improve early-warning performance.

## Protocol

- Dataset: `C:\Users\91888\Desktop\Sepsis\Sepsense\archive\Dataset.csv`
- Target: `sepsis onset within next 6 hours, pre-onset rows only`
- Split: `patient-group train/validation/test 60/20/20`
- Training recipe: 10:1 negative undersampling with the original PhysioNet XGBoost hyperparameters and early stopping
- Calibration: isotonic regression fitted on validation probabilities
- Alert budget: one alert per patient-day, target <= 5% false-alert patient-days
- Test set was not used for training, calibration, or threshold selection.

## Progress

| Feature set | Status | Features | ROC-AUC | AP | Brier | ECE | Precision | Recall | Patient sensitivity | False-alert day rate | Threshold | Elapsed (s) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| current_130 | completed | 130 | 0.8113 | 0.0533 | 0.0089 | 0.0001 | 0.0843 | 0.3162 | 0.3852 | 0.0385 | 0.0606 | 26.5 |
| no_time_unit | completed | 126 | 0.7517 | 0.0280 | 0.0090 | 0.0001 | 0.0604 | 0.0783 | 0.2395 | 0.0361 | 0.0479 | 63.7 |
| no_count | completed | 94 | 0.8068 | 0.0511 | 0.0088 | 0.0000 | 0.0827 | 0.2876 | 0.3453 | 0.0337 | 0.0487 | 30.7 |
| no_time_no_count | completed | 90 | 0.7189 | 0.0248 | 0.0090 | 0.0001 | 0.0595 | 0.0619 | 0.2236 | 0.0335 | 0.0465 | 35.0 |
| trend_enhanced | completed | 404 | 0.8088 | 0.0512 | 0.0088 | 0.0001 | 0.0804 | 0.2732 | 0.3353 | 0.0345 | 0.0575 | 151.1 |
| trend_clean | completed | 364 | 0.7579 | 0.0335 | 0.0090 | 0.0003 | 0.0659 | 0.1524 | 0.3154 | 0.0507 | 0.0455 | 190.3 |

## Findings

- Highest AP: `current_130` with `0.0533`.
- Highest patient sensitivity: `current_130` with `0.3852`.

## Reference baseline from previous benchmark

- ROC-AUC: `0.8113`
- AP: `0.0533`
- Patient sensitivity: `0.3852`
- False-alert day rate: `0.0385`

## Conclusions

- `current_130` exactly reproduced the previous baseline, so this experiment protocol is consistent.
- Removing time/unit features reduced AP from `0.0533` to `0.0280` and patient sensitivity from `0.3852` to `0.2395`; the model relies heavily on ICU time and unit context.
- Removing count features caused a smaller drop, so missingness/care-process signals help but are not the main driver.
- Removing both time/unit and count features reduced AP to `0.0248`, confirming dependence on contextual and measurement-process features.
- Trend features did not improve the model: `trend_enhanced` AP was `0.0512` and patient sensitivity was `0.3353`, both below `current_130`.
- More physiologic trend features alone are unlikely to solve the deployment gap.

## Next steps

1. Keep `current_130` as the benchmark feature set but treat time/unit dependence as a deployment risk.
2. Test alternative target definitions: 4h, 8h, and 12h prediction horizons.
3. Improve label quality using an explicit Sepsis-3 onset definition if the source data permits.
4. Run randomized hyperparameter search focused on AP and patient sensitivity at the fixed alert budget.
5. Validate externally on a different dataset before deployment.
