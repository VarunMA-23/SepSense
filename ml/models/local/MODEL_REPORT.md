# Sepsis Prediction Model Report

## Scope
- **Project**: `Sepsense`
- **Model artifacts**: `ml/models/local/`
- **Training script**: `ml/training/train_local.py`
- **Evaluation script**: `ml/training/evaluate_local.py`
- **Feature extraction**: `ml/features/feature_extractor.py`
- **Label generation**: `ml/features/label_generator.py`

## Model Summary
- **Task**: Binary classification — predict sepsis (`sepsis` vs `no sepsis`) for a hospital admission.
- **Algorithm**: `XGBoostClassifier` (`xgboost.sklearn.XGBClassifier`)
- **Objective**: `binary:logistic`
- **Evaluation metric during tuning**: `roc_auc`
- **Saved model**: `ml/models/local/sepsis_model.pkl` (233,918 bytes)

## Why XGBoost
XGBoost is used as a gradient-boosted decision tree ensemble for tabular clinical data. It fits this problem because:
- **Tabular clinical features**: Handles mixed numeric/binary/categorical-encoded features well.
- **Nonlinear interactions**: Captures complex relationships between vitals, labs, demographics, comorbidities, and SOFA.
- **Missingness robustness**: Tree ensembles are generally robust; this pipeline also explicitly imputes missing values.
- **Class imbalance support**: Works with imbalance strategies; training uses undersampling before fitting.
- **Performance/interpretability tradeoff**: Strong baseline for structured EHR data with feature importance available.
- **Probabilistic output**: `predict_proba` supports risk scoring and threshold tuning.

## Data & Labels
- **Database**: `_data/mimic_demo.db` (MIMIC-IV demo SQLite)
- **Dataset size (current DB)**: 275 admissions, 100 patients.
- **Label source**: ICD diagnosis codes in `diagnoses_icd` (`ml/features/label_generator.py`).
- **Sepsis ICD patterns**:
  - ICD-9: `99591`, `99592`, `9959%`, `038%`, `78552`, `7855%`
  - ICD-10: `A40%`, `A41%`, `R652%`
- **Observed class distribution (full extracted dataset)**: 25 sepsis / 250 non-sepsis (**9.09% sepsis prevalence**).

## Feature Set (23 features)
Defined by training artifact `feature_names.json` and extraction logic.

| # | Feature | Type/Source |
|---|---------|-------------|
| 1 | `age` | Demographic |
| 2 | `admission_location` | Demographic/categorical |
| 3 | `diabetes` | Comorbidity flag |
| 4 | `hypertension` | Comorbidity flag |
| 5 | `chronic_kidney_disease` | Comorbidity flag |
| 6 | `congestive_heart_failure` | Comorbidity flag |
| 7 | `copd` | Comorbidity flag |
| 8 | `cancer` | Comorbidity flag |
| 9 | `liver_disease` | Comorbidity flag |
| 10 | `heart_rate` | Vital |
| 11 | `sbp` | Vital |
| 12 | `dbp` | Vital |
| 13 | `map` | Vital (mean arterial pressure) |
| 14 | `resp_rate` | Vital |
| 15 | `spo2` | Vital |
| 16 | `gcs` | Vital/neurologic |
| 17 | `temperature` | Vital |
| 18 | `paco2` | Lab |
| 19 | `bilirubin` | Lab |
| 20 | `sofa_total` | SOFA score |
| 21 | `sofa_change` | SOFA temporal change (currently set to `0` in extractor) |
| 22 | `organ_dysfunction` | Derived: `1` if `sofa_total >= 2` else `0` |
| 23 | `mechanical_vent` | Procedure/ventilation flag |

## Training Pipeline
As implemented in `ml/training/train_local.py`:

1. **Feature extraction**: `FeatureExtractor.extract_dataset()` from MIMIC-IV SQLite.
2. **Label generation**: `LabelGenerator.generate_labels()` from ICD codes; merged on `hadm_id`.
3. **Categorical encoding**: `LabelEncoder` per object column; missing categorical values filled with `"MISSING"` before encoding.
4. **Train/test split**: `train_test_split(test_size=0.2, random_state=42, stratify=y)`.
5. **Missing value imputation**: `IterativeImputer(max_iter=10, random_state=42)` fit on train, applied to train/test.
6. **Class imbalance handling**: `RandomUnderSampler(random_state=42)` on training set only.
7. **Hyperparameter tuning**: `BayesSearchCV` with XGBoost, 5-fold stratified CV, `scoring="roc_auc"`, `n_iter=30`, `n_jobs=-1`.
8. **Evaluation**: ROC-AUC, classification report, confusion matrix on held-out test split (printed during training; not persisted as a metrics file).
9. **Artifact saving**: model, imputer, label encoder, feature names.

## Hyperparameters (Saved Model)
Extracted from `sepsis_model.pkl`:

| Parameter | Value |
|-----------|-------|
| `objective` | `binary:logistic` |
| `eval_metric` | `auc` |
| `n_estimators` | `300` |
| `max_depth` | `3` |
| `learning_rate` | `0.29999999999999993` |
| `subsample` | `1.0` |
| `colsample_bytree` | `0.6` |
| `min_child_weight` | `2` |
| `gamma` | `0.0` |
| `random_state` | `42` |

## Hyperparameter Search Space
From `train_local.py`:

| Parameter | Space |
|-----------|-------|
| `learning_rate` | `Real(0.01, 0.3, prior='log-uniform')` |
| `max_depth` | `Integer(3, 10)` |
| `min_child_weight` | `Integer(1, 10)` |
| `subsample` | `Real(0.6, 1.0)` |
| `colsample_bytree` | `Real(0.6, 1.0)` |
| `gamma` | `Real(0, 5)` |
| `n_estimators` | `Integer(50, 300)` |

## Preprocessing Artifacts
- **Imputer**: `IterativeImputer` (`ml/models/local/imputer.pkl`, 1,170,969 bytes), `max_iter=10`, `initial_strategy='mean'`, `random_state=42`.
- **Label encoder**: `ml/models/local/label_encoder.pkl` (732 bytes). Encoded categorical column: `admission_location` with classes: `['CLINIC REFERRAL', 'EMERGENCY ROOM', 'INFORMATION NOT AVAILABLE', 'INTERNAL TRANSFER TO OR FROM PSYCH', 'PACU', 'PHYSICIAN REFERRAL', 'PROCEDURE SITE', 'TRANSFER FROM HOSPITAL', 'TRANSFER FROM SKILLED NURSING FACILITY', 'WALK-IN/SELF REFERRAL']`.
- **Feature names**: `ml/models/local/feature_names.json`.

## Evaluation Results
### A. Full-dataset evaluation (ran via `evaluate_local.py --no-plots`)
**Important caveat**: `evaluate_local.py` extracts and evaluates on the full dataset (`max_admissions` default = all) without a train/test split. Because the model was trained on data from the same database, this is **not a proper held-out performance estimate** and may be optimistic/leaky. Treat as a sanity/inference check, not final generalization performance.

Command:
```bash
python -m ml.training.evaluate_local --no-plots
```

Observed output:
- **Test set size**: 275
- **Sepsis cases**: 25 (9.09%)
- **ROC-AUC**: 0.8546
- **Average Precision**: 0.4016

Classification report:

| Class | Precision | Recall | F1 | Support |
|------|-----------:|------:|---:|--------:|
| No Sepsis | 0.99 | 0.70 | 0.82 | 250 |
| Sepsis | 0.23 | 0.92 | 0.37 | 25 |
| Accuracy |  |  | 0.72 | 275 |
| Macro avg | 0.61 | 0.81 | 0.59 | 275 |
| Weighted avg | 0.92 | 0.72 | 0.78 | 275 |

Confusion matrix:

|  | Pred No Sepsis | Pred Sepsis |
|--|---------------:|------------:|
| **Actual No Sepsis** | 174 | 76 |
| **Actual Sepsis** | 2 | 23 |

### B. Training-time held-out evaluation
`train_local.py` performs an 80/20 stratified split and evaluates on the held-out test set, but **does not persist those metrics to disk**. Re-running training would be needed to capture exact held-out metrics; it is expensive due to BayesSearchCV (`n_iter=30`, 5-fold CV).

### C. Existing evaluation plots/artifacts
Present in `ml/models/local/evaluation/`:
- `confusion_matrix.png`
- `roc_curve.png`
- `pr_curve.png`
- `feature_importance.png`
- `feature_importance.csv`

These were generated previously by the evaluation workflow; verify they correspond to the intended evaluation protocol before external reporting.

## Feature Importance
From `ml/models/local/evaluation/feature_importance.csv` (model `feature_importances_`):

| Feature | Importance |
|---------|-----------:|
| age | 0.25198752 |
| chronic_kidney_disease | 0.17631981 |
| sofa_total | 0.12918167 |
| heart_rate | 0.12655340 |
| paco2 | 0.09319401 |
| bilirubin | 0.07816092 |
| spo2 | 0.07071313 |
| temperature | 0.03547307 |
| diabetes | 0.02298657 |
| gcs | 0.00669732 |
| resp_rate | 0.00362141 |
| dbp | 0.00303395 |
| map | 0.00125402 |
| sbp | 0.00082323 |
| admission_location | 0.00000000 |
| copd | 0.00000000 |
| congestive_heart_failure | 0.00000000 |
| hypertension | 0.00000000 |
| cancer | 0.00000000 |
| liver_disease | 0.00000000 |
| sofa_change | 0.00000000 |
| organ_dysfunction | 0.00000000 |
| mechanical_vent | 0.00000000 |

**Note**: Many comorbidity/SOFA-derived features have zero importance in this trained model. This may reflect small demo dataset size, feature sparsity, extraction quality, or redundancy.

## Limitations / Risks
- **Evaluation leakage risk**: `evaluate_local.py` evaluates on full extracted dataset, not a strict held-out test set.
- **Small dataset**: MIMIC-IV demo only (275 admissions, 25 sepsis cases) — high variance, limited generalizability.
- **Class imbalance**: 9.09% prevalence; undersampling helps training but discards majority-class data.
- **Label definition**: ICD-code based sepsis label; not identical to Sepsis-3 onset-time prediction. README states “predicting sepsis 6 hours before onset”, but current label generator uses admission-level ICD sepsis diagnosis presence.
- **Temporal leakage / target construction**: `before_time` support exists in extractor, but training pipeline extracts admission-level/latest features without explicit prediction-time alignment to 6-hour pre-onset.
- **Feature quality gaps**: `sofa_change` is hardcoded to `0`; several features have zero importance; mechanical ventilation detection depends on specific procedure itemids.
- **Missing metrics persistence**: Training does not save test metrics, CV results, or best params to a report file.
- **No calibration/threshold analysis**: Default 0.5 threshold; clinical deployment needs threshold tuning, calibration, and alert burden analysis.

## Next Steps
1. **Fix evaluation protocol**: Save held-out test split metrics during training; add separate train/val/test or temporal split; avoid full-dataset evaluation for reporting.
2. **Persist experiment metadata**: Save best BayesSearchCV params, CV score, test metrics, confusion matrix, ROC/PR, dataset counts, and git commit hash.
3. **Align labels with clinical target**: Implement Sepsis-3/time-based labeling for “6 hours before onset” prediction; prevent temporal leakage.
4. **Improve features**: Compute real `sofa_change`, validate itemid mappings, handle missingness/categorical unseen values, and review zero-importance features.
5. **Handle imbalance robustly**: Compare undersampling vs class weights (`scale_pos_weight`), SMOTE/SMOTENC, calibration, and threshold optimization.
6. **Train on full MIMIC-IV**: Move from demo DB to full dataset/BigQuery pipeline for stable performance.
7. **Model validation**: Add cross-validation reporting, bootstrap confidence intervals, calibration curve, subgroup checks, and external validation.
8. **Deployment readiness**: Package inference pipeline with preprocessing artifacts, schema validation, monitoring, and drift detection.
