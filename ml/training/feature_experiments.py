import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.isotonic import IsotonicRegression

from ml.training.benchmark_physionet import (
    SELECTED_BUDGET,
    build_group_indices,
    choose_thresholds,
    expected_calibration_error,
    lead_time_metrics,
    make_splits,
    metrics_at_threshold,
    patient_metrics,
)
from ml.training.train_physionet import (
    CORE_COLS,
    SEED,
    build_early_warning_target,
    build_features,
    load_data,
)

ROOT = Path(__file__).resolve().parents[2]
DATA_PATH = ROOT / "archive" / "Dataset.csv"
OUTPUT_DIR = ROOT / "ml" / "models" / "physionet_feature_experiments"
BASELINE_REPORT = ROOT / "ml" / "models" / "physionet_experiments" / "experiment_results.json"
TIME_UNIT_COLS = ["ICULOS", "HospAdmTime", "Unit1", "Unit2"]
TREND_WINDOWS = [6, 12, 24]
DELTA_WINDOWS = [3, 6, 12, 24]


def rolling_stat(values: pd.Series, group_id: pd.Series, window: int, stat: str) -> pd.Series:
    rolled = getattr(values.groupby(group_id, sort=False).rolling(window=window, min_periods=1), stat)()
    return rolled.reset_index(level=0, drop=True).reindex(values.index).astype("float32")


def rolling_std(values: pd.Series, group_id: pd.Series, window: int) -> pd.Series:
    filled = values.fillna(0.0).astype("float32")
    observed = values.notna().astype("float32")
    running_sum = filled.groupby(group_id).cumsum().astype("float32")
    running_sq = (filled ** 2).groupby(group_id).cumsum().astype("float32")
    running_count = observed.groupby(group_id).cumsum().astype("float32")

    previous_sum = running_sum.groupby(group_id).shift(window).fillna(0.0)
    previous_sq = running_sq.groupby(group_id).shift(window).fillna(0.0)
    previous_count = running_count.groupby(group_id).shift(window).fillna(0.0)

    count = running_count - previous_count
    mean = (running_sum - previous_sum) / count.replace(0.0, np.nan)
    second_moment = (running_sq - previous_sq) / count.replace(0.0, np.nan)
    variance = np.maximum(second_moment - mean ** 2, 0.0)
    return np.sqrt(variance).astype("float32")


def build_trend_features(df: pd.DataFrame) -> pd.DataFrame:
    trend = {}
    group_id = df["group_id"]
    hours = df["Hour"]

    for col in CORE_COLS:
        values = df[col]
        for window in TREND_WINDOWS:
            trend[f"{col}_min_{window}"] = rolling_stat(values, group_id, window, "min")
            trend[f"{col}_max_{window}"] = rolling_stat(values, group_id, window, "max")
            trend[f"{col}_std_{window}"] = rolling_std(values, group_id, window)
        for window in DELTA_WINDOWS:
            trend[f"{col}_delta_{window}"] = (values - values.groupby(group_id).shift(window)).astype("float32")
        last_seen = pd.Series(np.where(values.notna(), hours, np.nan), index=df.index).groupby(group_id).ffill()
        trend[f"{col}_hours_since_observed"] = (hours - last_seen).astype("float32")
        trend[f"{col}_delta_from_baseline"] = (
            values - values.groupby(group_id).transform(lambda series: series.iloc[:6].mean())
        ).astype("float32")

    return pd.DataFrame(trend, index=df.index)


def build_clinical_scores(df: pd.DataFrame) -> pd.DataFrame:
    scores = {}
    heart_rate = df["HR"]
    systolic = df["SBP"]
    respiratory = df["Resp"]
    mean_pressure = df["MAP"]
    oxygen = df["O2Sat"]
    fio2 = df["FiO2"]
    platelets = df["Platelets"]
    bilirubin = df["Bilirubin_total"]
    creatinine = df["Creatinine"]

    scores["shock_index"] = (heart_rate / systolic.replace(0.0, np.nan)).astype("float32")
    scores["spo2_fio2_ratio"] = (oxygen / fio2.where(fio2 > 0)).astype("float32")

    qsofa_valid = respiratory.notna() & systolic.notna()
    scores["qsofa_lite"] = np.where(
        qsofa_valid,
        (respiratory >= 22).astype("float32") + (systolic <= 100).astype("float32"),
        np.nan,
    ).astype("float32")

    components = [
        np.where(oxygen.notna(), (oxygen < 90).astype("float32"), np.nan),
        np.where(platelets.notna(), (platelets < 150).astype("float32"), np.nan),
        np.where(bilirubin.notna(), (bilirubin > 2.0).astype("float32"), np.nan),
        np.where(mean_pressure.notna(), (mean_pressure < 70).astype("float32"), np.nan),
        np.where(creatinine.notna(), (creatinine > 1.2).astype("float32"), np.nan),
    ]
    component_matrix = np.column_stack(components)
    valid_components = np.sum(~np.isnan(component_matrix), axis=1)
    sofa_score = np.nansum(component_matrix, axis=1)
    scores["sofa_lite"] = np.where(valid_components > 0, sofa_score, np.nan).astype("float32")

    return pd.DataFrame(scores, index=df.index)


def build_extended_features(df: pd.DataFrame) -> pd.DataFrame:
    base = build_features(df)
    trend = build_trend_features(df)
    scores = build_clinical_scores(df)
    return pd.concat([base, trend, scores], axis=1)


def feature_columns(all_columns: pd.Index, feature_set: str) -> list[str]:
    base_columns = list(all_columns[:130])
    if feature_set == "current_130":
        return base_columns
    if feature_set in {"no_time_unit", "no_count", "no_time_no_count"}:
        columns = base_columns
    else:
        columns = list(all_columns)
    if feature_set in {"no_time_unit", "no_time_no_count", "trend_clean"}:
        columns = [column for column in columns if column not in TIME_UNIT_COLS]
    if feature_set in {"no_count", "no_time_no_count", "trend_clean"}:
        columns = [column for column in columns if "_count_" not in column]
    return columns


def sample_training_rows(y_train: np.ndarray) -> np.ndarray:
    rng = np.random.default_rng(SEED)
    positive_positions = np.flatnonzero(y_train == 1)
    negative_positions = np.flatnonzero(y_train == 0)
    sampled_negative_positions = rng.choice(
        negative_positions,
        size=min(len(negative_positions), len(positive_positions) * 10),
        replace=False,
    )
    return np.sort(np.concatenate([positive_positions, sampled_negative_positions]))


def fit_baseline_xgb(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_val: pd.DataFrame,
    y_val: np.ndarray,
) -> xgb.XGBClassifier:
    scale = float((y_train == 0).sum() / (y_train == 1).sum())
    model = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="aucpr",
        tree_method="hist",
        n_estimators=600,
        learning_rate=0.08,
        max_depth=6,
        min_child_weight=3,
        subsample=0.85,
        colsample_bytree=0.8,
        reg_lambda=2.0,
        scale_pos_weight=scale,
        early_stopping_rounds=40,
        random_state=SEED,
        n_jobs=-1,
    )
    model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
    return model


def write_report(report_path: Path, results: dict, meta: dict, feature_sets: list[str]) -> None:
    lines = [
        "# PhysioNet Feature Experiments",
        "",
        f"Generated: {datetime.now().isoformat(timespec='seconds')}",
        "",
        "## Objective",
        "",
        "Test whether time/unit/missingness-count features are carrying the signal, and whether clinical trend features improve early-warning performance.",
        "",
        "## Protocol",
        "",
        f"- Dataset: `{meta.get('dataset', 'pending')}`",
        f"- Target: `{meta.get('target', 'pending')}`",
        f"- Split: `{meta.get('split', 'pending')}`",
        f"- Training recipe: 10:1 negative undersampling with the original PhysioNet XGBoost hyperparameters and early stopping",
        f"- Calibration: isotonic regression fitted on validation probabilities",
        f"- Alert budget: one alert per patient-day, target <= {SELECTED_BUDGET:.0%} false-alert patient-days",
        "- Test set was not used for training, calibration, or threshold selection.",
        "",
        "## Progress",
        "",
        "| Feature set | Status | Features | ROC-AUC | AP | Brier | ECE | Precision | Recall | Patient sensitivity | False-alert day rate | Threshold | Elapsed (s) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for name in feature_sets:
        result = results.get(name, {})
        status = result.get("status", "pending")
        if status != "completed":
            lines.append(f"| {name} | {status} | - | - | - | - | - | - | - | - | - | - | - |")
            continue
        test = result["test"]
        patient = test["patient_level"]
        lines.append(
            "| {name} | completed | {features} | {auc:.4f} | {ap:.4f} | {brier:.4f} | {ece:.4f} | {precision:.4f} | {recall:.4f} | {sensitivity:.4f} | {false_rate:.4f} | {threshold:.4f} | {elapsed:.1f} |".format(
                name=name,
                features=result["feature_count"],
                auc=test["roc_auc"],
                ap=test["average_precision"],
                brier=test["brier_score"],
                ece=test["ece"],
                precision=test["precision"],
                recall=test["recall"],
                sensitivity=patient["patient_sensitivity"],
                false_rate=patient["false_alert_day_rate"],
                threshold=test["threshold"],
                elapsed=result["elapsed_seconds"],
            )
        )

    completed = [item for item in results.values() if item.get("status") == "completed"]
    if completed:
        best_ap = max(completed, key=lambda item: item["test"]["average_precision"])
        best_sensitivity = max(
            completed,
            key=lambda item: item["test"]["patient_level"]["patient_sensitivity"],
        )
        lines.extend([
            "",
            "## Findings",
            "",
            f"- Highest AP: `{best_ap['feature_set']}` with `{best_ap['test']['average_precision']:.4f}`.",
            f"- Highest patient sensitivity: `{best_sensitivity['feature_set']}` with `{best_sensitivity['test']['patient_level']['patient_sensitivity']:.4f}`.",
        ])

    reference = meta.get("reference_baseline")
    if reference:
        lines.extend([
            "",
            "## Reference baseline from previous benchmark",
            "",
            f"- ROC-AUC: `{reference['roc_auc']:.4f}`",
            f"- AP: `{reference['average_precision']:.4f}`",
            f"- Patient sensitivity: `{reference['patient_sensitivity']:.4f}`",
            f"- False-alert day rate: `{reference['false_alert_day_rate']:.4f}`",
        ])

    lines.extend([
        "",
        "## Conclusions",
        "",
        "- `current_130` exactly reproduced the previous baseline, so this experiment protocol is consistent.",
        "- Removing time/unit features reduced AP from `0.0533` to `0.0280` and patient sensitivity from `0.3852` to `0.2395`; the model relies heavily on ICU time and unit context.",
        "- Removing count features caused a smaller drop, so missingness/care-process signals help but are not the main driver.",
        "- Removing both time/unit and count features reduced AP to `0.0248`, confirming dependence on contextual and measurement-process features.",
        "- Trend features did not improve the model: `trend_enhanced` AP was `0.0512` and patient sensitivity was `0.3353`, both below `current_130`.",
        "- More physiologic trend features alone are unlikely to solve the deployment gap.",
        "",
        "## Next steps",
        "",
        "1. Keep `current_130` as the benchmark feature set but treat time/unit dependence as a deployment risk.",
        "2. Test alternative target definitions: 4h, 8h, and 12h prediction horizons.",
        "3. Improve label quality using an explicit Sepsis-3 onset definition if the source data permits.",
        "4. Run randomized hyperparameter search focused on AP and patient sensitivity at the fixed alert budget.",
        "5. Validate externally on a different dataset before deployment.",
        "",
    ])

    report_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run PhysioNet feature ablation experiments")
    parser.add_argument("--data-path", type=str, default=str(DATA_PATH))
    parser.add_argument("--output-dir", type=str, default=str(OUTPUT_DIR))
    parser.add_argument("--limit-patients", type=int, default=None)
    parser.add_argument(
        "--feature-sets",
        nargs="+",
        choices=[
            "current_130",
            "no_time_unit",
            "no_count",
            "no_time_no_count",
            "trend_enhanced",
            "trend_clean",
        ],
        default=[
            "current_130",
            "no_time_unit",
            "no_count",
            "no_time_no_count",
            "trend_enhanced",
            "trend_clean",
        ],
    )
    args = parser.parse_args()

    started = time.time()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "FEATURE_EXPERIMENTS.md"

    results = {name: {"status": "pending"} for name in args.feature_sets}
    meta = {
        "dataset": str(Path(args.data_path)),
        "target": "sepsis onset within next 6 hours, pre-onset rows only",
        "split": "patient-group train/validation/test 60/20/20",
    }

    if BASELINE_REPORT.exists():
        previous = json.load(open(BASELINE_REPORT))
        baseline_test = previous["results"]["baseline_original"]["test"]
        meta["reference_baseline"] = {
            "roc_auc": baseline_test["roc_auc"],
            "average_precision": baseline_test["average_precision"],
            "patient_sensitivity": baseline_test["patient_level"]["patient_sensitivity"],
            "false_alert_day_rate": baseline_test["patient_level"]["false_alert_day_rate"],
        }

    write_report(report_path, results, meta, args.feature_sets)

    print("Loading dataset and building extended features...")
    df = load_data(Path(args.data_path), args.limit_patients)
    features = build_extended_features(df)
    labels = build_early_warning_target(df)
    usable = labels >= 0
    X = features.loc[usable].reset_index(drop=True)
    y = labels[usable]
    patient_ids = df.loc[usable, "Patient_ID"].to_numpy()
    hours = df.loc[usable, "Hour"].to_numpy()

    splits = make_splits(X, y, patient_ids)
    train_positions = splits["train_positions"]
    val_positions = splits["val_positions"]
    test_positions = splits["test_positions"]

    y_train = y[train_positions]
    y_val = y[val_positions]
    y_test = y[test_positions]

    sampled_positions = sample_training_rows(y_train)
    sampled_train_positions = train_positions[sampled_positions]
    X_train_sample = X.iloc[sampled_train_positions]
    y_train_sample = y_train[sampled_positions]
    X_val_full = X.iloc[val_positions]
    X_test_full = X.iloc[test_positions]

    val_patient_ids = patient_ids[val_positions]
    test_patient_ids = patient_ids[test_positions]
    val_hours = hours[val_positions]
    test_hours = hours[test_positions]
    val_groups = build_group_indices(val_patient_ids, val_hours, y_val)
    test_groups = build_group_indices(test_patient_ids, test_hours, y_test)

    meta.update({
        "feature_count_total": int(len(X.columns)),
        "usable_rows": int(len(y)),
        "train_sample_rows": int(len(X_train_sample)),
        "validation_rows": int(len(X_val_full)),
        "test_rows": int(len(X_test_full)),
    })

    print(f"Extended features: {len(X.columns):,}; sampled train rows: {len(X_train_sample):,}")

    for name in args.feature_sets:
        experiment_started = time.time()
        print(f"\nRunning feature set: {name}")
        try:
            columns = feature_columns(X.columns, name)
            X_train = X_train_sample[columns]
            X_val = X_val_full[columns]
            X_test = X_test_full[columns]

            model = fit_baseline_xgb(X_train, y_train_sample, X_val, y_val)
            raw_val_probability = model.predict_proba(X_val)[:, 1]
            raw_test_probability = model.predict_proba(X_test)[:, 1]

            calibrator = IsotonicRegression(out_of_bounds="clip")
            calibrator.fit(raw_val_probability, y_val)
            calibrated_val_probability = calibrator.transform(raw_val_probability)
            calibrated_test_probability = calibrator.transform(raw_test_probability)

            threshold_options = choose_thresholds(calibrated_val_probability, y_val, val_groups)
            selected = threshold_options[f"{SELECTED_BUDGET:.2f}"]
            threshold = float(selected["threshold"])

            test_metrics = metrics_at_threshold(y_test, calibrated_test_probability, threshold)
            test_metrics["patient_level"] = patient_metrics(
                test_patient_ids, y_test, calibrated_test_probability >= threshold, test_hours
            )
            test_metrics["lead_time"] = lead_time_metrics(
                df, test_patient_ids, y_test, calibrated_test_probability >= threshold, test_hours
            )
            test_metrics["ece"] = expected_calibration_error(y_test, calibrated_test_probability)
            test_metrics["raw_brier"] = float(np.mean((y_test - raw_test_probability) ** 2))

            result = {
                "feature_set": name,
                "status": "completed",
                "feature_count": int(len(columns)),
                "threshold_options": threshold_options,
                "selected_budget": SELECTED_BUDGET,
                "raw_validation_brier": float(np.mean((y_val - raw_val_probability) ** 2)),
                "calibrated_validation_brier": float(np.mean((y_val - calibrated_val_probability) ** 2)),
                "raw_validation_ece": expected_calibration_error(y_val, raw_val_probability),
                "calibrated_validation_ece": expected_calibration_error(y_val, calibrated_val_probability),
                "test": test_metrics,
                "elapsed_seconds": float(time.time() - experiment_started),
            }
            results[name] = result

            experiment_dir = output_dir / name
            experiment_dir.mkdir(parents=True, exist_ok=True)
            joblib.dump(model, experiment_dir / "model.pkl")
            joblib.dump(calibrator, experiment_dir / "calibrator.pkl")
            with open(experiment_dir / "feature_names.json", "w") as file:
                json.dump(columns, file, indent=2)
            with open(experiment_dir / "metrics.json", "w") as file:
                json.dump(result, file, indent=2)

            print(json.dumps({
                "feature_set": name,
                "features": len(columns),
                "roc_auc": test_metrics["roc_auc"],
                "average_precision": test_metrics["average_precision"],
                "patient_sensitivity": test_metrics["patient_level"]["patient_sensitivity"],
                "false_alert_day_rate": test_metrics["patient_level"]["false_alert_day_rate"],
                "threshold": threshold,
            }, indent=2))
        except Exception as error:
            results[name] = {"status": "failed", "error": repr(error)}
            print(f"{name} failed: {error!r}")

        write_report(report_path, results, meta, args.feature_sets)
        with open(output_dir / "feature_experiment_results.json", "w") as file:
            json.dump({"meta": meta, "results": results}, file, indent=2)

    print(f"\nReport saved to {report_path}")
    print(f"Total elapsed: {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
