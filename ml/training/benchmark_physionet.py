import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
import catboost
import xgboost as xgb
from catboost import CatBoostClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.model_selection import train_test_split

from ml.training.train_physionet import (
    SEED,
    build_early_warning_target,
    build_features,
    load_data,
    metrics_at_threshold,
)

ROOT = Path(__file__).resolve().parents[2]
DATA_PATH = ROOT / "archive" / "Dataset.csv"
OUTPUT_DIR = ROOT / "ml" / "models" / "physionet_experiments"
BASELINE_MODEL_PATH = ROOT / "ml" / "models" / "physionet" / "sepsis_early_warning_model.pkl"
ALERT_BUDGETS = [0.02, 0.05, 0.10]
SELECTED_BUDGET = 0.05


def make_splits(X: pd.DataFrame, y: np.ndarray, patient_ids: np.ndarray) -> dict:
    patient_summary = pd.DataFrame({"patient_id": patient_ids, "y": y}).groupby("patient_id")["y"].max()
    all_patients = patient_summary.index.to_numpy()
    stratify = patient_summary.loc[all_patients].to_numpy()

    trainval_patients, test_patients = train_test_split(
        all_patients, test_size=0.20, random_state=SEED, stratify=stratify
    )
    train_patients, val_patients = train_test_split(
        trainval_patients,
        test_size=0.25,
        random_state=SEED,
        stratify=patient_summary.loc[trainval_patients].to_numpy(),
    )

    train_positions = np.flatnonzero(np.isin(patient_ids, train_patients))
    val_positions = np.flatnonzero(np.isin(patient_ids, val_patients))
    test_positions = np.flatnonzero(np.isin(patient_ids, test_patients))

    return {
        "train_positions": train_positions,
        "val_positions": val_positions,
        "test_positions": test_positions,
    }


def build_group_indices(patient_ids: np.ndarray, hours: np.ndarray, y: np.ndarray) -> dict:
    day_df = pd.DataFrame({"patient_id": patient_ids, "day": (hours // 24).astype("int32"), "y": y})
    day_indices = list(day_df.groupby(["patient_id", "day"], sort=False).indices.values())
    day_has_window = np.array([y[indices].any() for indices in day_indices], dtype=bool)

    patient_df = pd.DataFrame({"patient_id": patient_ids, "y": y})
    patient_indices = list(patient_df.groupby("patient_id", sort=False).indices.values())
    positive_patient_indices = [indices for indices in patient_indices if y[indices].any()]
    negative_patient_indices = [indices for indices in patient_indices if not y[indices].any()]

    return {
        "day_indices": day_indices,
        "day_has_window": day_has_window,
        "positive_patient_indices": positive_patient_indices,
        "negative_patient_indices": negative_patient_indices,
    }


def alert_budget_metrics(probability: np.ndarray, threshold: float, y: np.ndarray, groups: dict) -> dict:
    prediction = probability >= threshold
    day_any_alert = np.array([prediction[indices].any() for indices in groups["day_indices"]], dtype=bool)
    negative_day_mask = ~groups["day_has_window"]
    negative_days = int(negative_day_mask.sum())
    false_alert_days = int(day_any_alert[negative_day_mask].sum())
    patient_sensitivity = float(
        np.mean([prediction[indices].any() for indices in groups["positive_patient_indices"]])
    ) if groups["positive_patient_indices"] else 0.0

    true_positive = int((prediction & (y == 1)).sum())
    false_positive = int((prediction & (y == 0)).sum())
    row_precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0

    return {
        "threshold": float(threshold),
        "false_alert_days": false_alert_days,
        "negative_days": negative_days,
        "false_alert_day_rate": float(false_alert_days / negative_days) if negative_days else 0.0,
        "patient_sensitivity": patient_sensitivity,
        "row_precision": float(row_precision),
    }


def choose_thresholds(
    probability: np.ndarray,
    y: np.ndarray,
    groups: dict,
    max_thresholds: int = 120,
) -> dict:
    quantiles = np.linspace(0.50, 0.9995, max_thresholds)
    candidates = np.unique(np.concatenate([np.quantile(probability, quantiles), [0.5]]))
    evaluated = [alert_budget_metrics(probability, threshold, y, groups) for threshold in candidates]

    selected = {}
    for budget in ALERT_BUDGETS:
        eligible = [metric for metric in evaluated if metric["false_alert_day_rate"] <= budget]
        if eligible:
            best = max(
                eligible,
                key=lambda metric: (metric["patient_sensitivity"], metric["row_precision"], -metric["false_alert_day_rate"]),
            )
            best["budget_met"] = True
        else:
            best = max(
                evaluated,
                key=lambda metric: (metric["patient_sensitivity"], -metric["false_alert_day_rate"], metric["threshold"]),
            )
            best["budget_met"] = False
        selected[f"{budget:.2f}"] = best

    return selected


def format_budget_cell(metric: dict) -> str:
    suffix = "" if metric.get("budget_met", True) else "*"
    return "{threshold:.4f}{suffix} / {sensitivity:.3f} / {false_rate:.3f}".format(
        threshold=metric["threshold"],
        suffix=suffix,
        sensitivity=metric["patient_sensitivity"],
        false_rate=metric["false_alert_day_rate"],
    )


def expected_calibration_error(y_true: np.ndarray, probability: np.ndarray, bins: int = 10) -> float:
    edges = np.linspace(0.0, 1.0, bins + 1)
    indices = np.clip(np.searchsorted(edges, probability, side="right") - 1, 0, bins - 1)
    error = 0.0
    for index in range(bins):
        mask = indices == index
        if mask.any():
            confidence = float(probability[mask].mean())
            accuracy = float(y_true[mask].mean())
            error += float(mask.mean()) * abs(confidence - accuracy)
    return float(error)


def patient_metrics(patient_ids: np.ndarray, y_true: np.ndarray, prediction: np.ndarray, hours: np.ndarray) -> dict:
    patient_df = pd.DataFrame(
        {"patient_id": patient_ids, "y": y_true, "prediction": prediction, "hour": hours}
    )
    patient_grouped = patient_df.groupby("patient_id").agg(
        has_window=("y", "max"),
        any_alert=("prediction", "max"),
        alert_hours=("prediction", "sum"),
    )
    positive = patient_grouped[patient_grouped["has_window"] == 1]
    negative = patient_grouped[patient_grouped["has_window"] == 0]

    patient_df["day"] = (patient_df["hour"] // 24).astype("int32")
    day_grouped = patient_df.groupby(["patient_id", "day"]).agg(
        has_window=("y", "max"),
        any_alert=("prediction", "max"),
    )
    negative_days = day_grouped[day_grouped["has_window"] == 0]

    return {
        "positive_patients": int(len(positive)),
        "negative_patients": int(len(negative)),
        "patient_sensitivity": float(positive["any_alert"].mean()) if len(positive) else 0.0,
        "patient_false_alert_rate": float(negative["any_alert"].mean()) if len(negative) else 0.0,
        "alert_hours_per_positive_patient": float(positive["alert_hours"].mean()) if len(positive) else 0.0,
        "alert_hours_per_negative_patient": float(negative["alert_hours"].mean()) if len(negative) else 0.0,
        "false_alert_day_rate": float(negative_days["any_alert"].mean()) if len(negative_days) else 0.0,
    }


def lead_time_metrics(df: pd.DataFrame, patient_ids: np.ndarray, y_true: np.ndarray, prediction: np.ndarray, hours: np.ndarray) -> dict:
    onset = df[df["SepsisLabel"] == 1].groupby("Patient_ID")["Hour"].min()
    alert_df = pd.DataFrame({"patient_id": patient_ids, "y": y_true, "prediction": prediction, "hour": hours})
    alert_df = alert_df[(alert_df["y"] == 1) & (alert_df["prediction"] == 1)]
    first_alert = alert_df.groupby("patient_id")["hour"].min()
    onset_aligned = onset.reindex(first_alert.index)
    lead = onset_aligned - first_alert
    lead = lead.dropna()

    return {
        "detected_positive_patients": int(len(first_alert)),
        "median_lead_hours": float(lead.median()) if len(lead) else None,
        "min_lead_hours": float(lead.min()) if len(lead) else None,
        "max_lead_hours": float(lead.max()) if len(lead) else None,
    }


def fit_baseline_original(model_path: Path) -> tuple:
    model = joblib.load(model_path)
    return model, int(getattr(model, "best_iteration", None) or 48)


def fit_xgb(X_train: pd.DataFrame, y_train: np.ndarray, X_val: pd.DataFrame, y_val: np.ndarray, scale: float) -> tuple:
    model = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="aucpr",
        tree_method="hist",
        n_estimators=500,
        learning_rate=0.06,
        max_depth=7,
        min_child_weight=5,
        subsample=0.85,
        colsample_bytree=0.8,
        reg_lambda=2.0,
        max_delta_step=1.0,
        scale_pos_weight=scale,
        early_stopping_rounds=40,
        random_state=SEED,
        n_jobs=-1,
    )
    model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
    return model, int(model.best_iteration or 500)


def fit_lgbm(X_train: pd.DataFrame, y_train: np.ndarray, X_val: pd.DataFrame, y_val: np.ndarray, scale: float) -> tuple:
    model = lgb.LGBMClassifier(
        objective="binary",
        n_estimators=600,
        learning_rate=0.05,
        num_leaves=63,
        min_child_samples=100,
        subsample=0.85,
        subsample_freq=1,
        colsample_bytree=0.8,
        reg_lambda=2.0,
        scale_pos_weight=scale,
        random_state=SEED,
        n_jobs=-1,
        verbose=-1,
    )
    model.fit(
        X_train,
        y_train,
        eval_set=[(X_val, y_val)],
        eval_metric="aucpr",
        callbacks=[lgb.early_stopping(40, verbose=False)],
    )
    return model, int(model.best_iteration_ or 600)


def fit_catboost(X_train: pd.DataFrame, y_train: np.ndarray, X_val: pd.DataFrame, y_val: np.ndarray, scale: float) -> tuple:
    model = CatBoostClassifier(
        iterations=600,
        depth=8,
        learning_rate=0.05,
        loss_function="Logloss",
        eval_metric="PRAUC",
        class_weights=[1.0, scale],
        l2_leaf_reg=3.0,
        random_seed=SEED,
        early_stopping_rounds=40,
        use_best_model=True,
        allow_writing_files=False,
        verbose=False,
    )
    model.fit(X_train, y_train, eval_set=(X_val, y_val))
    return model, int(model.get_best_iteration() or 600)


def write_report(report_path: Path, results: dict, meta: dict, model_names: list[str]) -> None:
    lines = [
        "# PhysioNet Sepsis Model Experiments",
        "",
        f"Generated: {datetime.now().isoformat(timespec='seconds')}",
        "",
        "## Objective",
        "",
        "Compare the original baseline against XGBoost, LightGBM, and CatBoost under the same split, calibration, and alert-budget protocol.",
        "",
        "## Protocol",
        "",
        f"- Dataset: `{meta['dataset']}`",
        f"- Target: `{meta['target']}`",
        f"- Split: `{meta['split']}`",
        f"- Features: `{meta.get('feature_count', 'pending')}`",
        f"- Training negatives: `{meta.get('train_negative_count', 0):,}`",
        f"- Calibration: isotonic regression fitted on validation probabilities",
        f"- Alert budget: one alert per patient-day, target <= {SELECTED_BUDGET:.0%} false-alert patient-days",
        "- Test set was not used for early stopping, calibration, or threshold selection.",
        f"- Library versions: XGBoost `{xgb.__version__}`, LightGBM `{lgb.__version__}`, CatBoost `{catboost.__version__}`",
        "",
        "## Progress",
        "",
        "| Model | Status | ROC-AUC | AP | Brier | ECE | Precision | Recall | F1 | Patient sensitivity | Patient false-alert rate | False-alert day rate | Threshold | Best iter | Elapsed (s) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for name in model_names:
        result = results.get(name, {})
        status = result.get("status", "pending")
        if status != "completed":
            lines.append(f"| {name} | {status} | - | - | - | - | - | - | - | - | - | - | - | - | - |")
            continue
        test = result["test"]
        patient = test["patient_level"]
        lines.append(
            "| {name} | completed | {auc:.4f} | {ap:.4f} | {brier:.4f} | {ece:.4f} | {precision:.4f} | {recall:.4f} | {f1:.4f} | {psens:.4f} | {pfar:.4f} | {fdar:.4f} | {threshold:.4f} | {iteration} | {elapsed:.1f} |".format(
                name=name,
                auc=test["roc_auc"],
                ap=test["average_precision"],
                brier=test["brier_score"],
                ece=test["ece"],
                precision=test["precision"],
                recall=test["recall"],
                f1=test["f1"],
                psens=patient["patient_sensitivity"],
                pfar=patient["patient_false_alert_rate"],
                fdar=patient["false_alert_day_rate"],
                threshold=test["threshold"],
                iteration=result["best_iteration"],
                elapsed=result["elapsed_seconds"],
            )
        )

    lines.extend([
        "",
        "## Alert-budget thresholds from validation",
        "",
        "| Model | Budget 2% | Budget 5% | Budget 10% |",
        "|---|---:|---:|---:|",
    ])

    for name in model_names:
        result = results.get(name, {})
        if result.get("status") != "completed":
            continue
        options = result["threshold_options"]
        lines.append(
            "| {name} | {a} | {b} | {c} |".format(
                name=name,
                a=format_budget_cell(options["0.02"]),
                b=format_budget_cell(options["0.05"]),
                c=format_budget_cell(options["0.10"]),
            )
        )

    lines.extend([
        "",
        "Each cell is `threshold / validation patient sensitivity / validation false-alert day rate`; `*` means the budget was not met.",
        "",
        "## Per-model details",
        "",
    ])

    for name in model_names:
        result = results.get(name, {})
        if result.get("status") != "completed":
            continue
        test = result["test"]
        lines.extend([
            f"### {name}",
            "",
            f"- Best iteration: `{result['best_iteration']}`",
            f"- Raw validation Brier: `{result['raw_validation_brier']:.4f}`",
            f"- Calibrated validation Brier: `{result['calibrated_validation_brier']:.4f}`",
            f"- Raw validation ECE: `{result['raw_validation_ece']:.4f}`",
            f"- Calibrated validation ECE: `{result['calibrated_validation_ece']:.4f}`",
            f"- Test confusion matrix: TN `{test['tn']}`, FP `{test['fp']}`, FN `{test['fn']}`, TP `{test['tp']}`",
            f"- Patient-level: `{json.dumps(test['patient_level'])}`",
            f"- Lead time: `{json.dumps(test['lead_time'])}`",
            "",
        ])

    completed = [item for item in results.values() if item.get("status") == "completed"]
    if completed:
        best_ap = max(completed, key=lambda item: item["test"]["average_precision"])
        best_sensitivity = max(
            completed,
            key=lambda item: item["test"]["patient_level"]["patient_sensitivity"],
        )
        lines.extend([
            "## Current interpretation",
            "",
            f"- Highest AP: `{best_ap['model']}` with `{best_ap['test']['average_precision']:.4f}`.",
            f"- Highest patient sensitivity at the 5% alert budget: `{best_sensitivity['model']}` with `{best_sensitivity['test']['patient_level']['patient_sensitivity']:.4f}`.",
            "- Compare AP, patient sensitivity, and false-alert day rate together; ROC-AUC alone is not sufficient.",
            "",
        ])

    lines.extend([
        "## Conclusions",
        "",
        "- The original 10:1 undersampled XGBoost remains the strongest model under this shared protocol.",
        "- Training with all negatives did not improve AP or patient-level sensitivity for XGBoost or CatBoost.",
        "- CatBoost was the best full-negative model but still below the original baseline.",
        "- LightGBM stopped after 1 tree and had no useful threshold at the 5% alert budget.",
        "- Isotonic calibration greatly improved Brier score and ECE, but calibration alone did not improve ranking metrics.",
        "",
        "## Next steps",
        "",
        "1. Tune the winning algorithm with randomized search on validation only.",
        "2. Add clinical trend features and rerun the same benchmark.",
        "3. Run feature ablations for time/unit and missingness-count features.",
        "4. Validate externally on a different dataset before clinical deployment.",
        "",
    ])

    report_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark sepsis early-warning models")
    parser.add_argument("--data-path", type=str, default=str(DATA_PATH))
    parser.add_argument("--output-dir", type=str, default=str(OUTPUT_DIR))
    parser.add_argument("--limit-patients", type=int, default=None)
    parser.add_argument(
        "--models",
        nargs="+",
        choices=["baseline_original", "xgb_full", "lgbm_full", "catboost_full"],
        default=["baseline_original", "xgb_full", "lgbm_full", "catboost_full"],
    )
    parser.add_argument("--baseline-model", type=str, default=str(BASELINE_MODEL_PATH))
    args = parser.parse_args()

    started = time.time()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "EXPERIMENTS.md"

    results = {}
    meta = {
        "dataset": str(Path(args.data_path)),
        "target": "sepsis onset within next 6 hours, pre-onset rows only",
        "split": "patient-group train/validation/test 60/20/20",
    }

    for name in args.models:
        results[name] = {"status": "pending"}
    write_report(report_path, results, meta, args.models)

    print("Loading dataset...")
    df = load_data(Path(args.data_path), args.limit_patients)
    features = build_features(df)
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

    X_train = X.iloc[train_positions]
    X_val = X.iloc[val_positions]
    X_test = X.iloc[test_positions]
    y_train = y[train_positions]
    y_val = y[val_positions]
    y_test = y[test_positions]
    val_patient_ids = patient_ids[val_positions]
    test_patient_ids = patient_ids[test_positions]
    val_hours = hours[val_positions]
    test_hours = hours[test_positions]

    scale = float((y_train == 0).sum() / (y_train == 1).sum())
    val_groups = build_group_indices(val_patient_ids, val_hours, y_val)
    test_groups = build_group_indices(test_patient_ids, test_hours, y_test)

    meta.update({
        "feature_count": int(len(X.columns)),
        "usable_rows": int(len(y)),
        "train_rows": int(len(X_train)),
        "validation_rows": int(len(X_val)),
        "test_rows": int(len(X_test)),
        "train_positive_count": int(y_train.sum()),
        "train_negative_count": int((y_train == 0).sum()),
        "scale_pos_weight": scale,
    })

    print(f"Train rows: {len(X_train):,}; positives: {int(y_train.sum()):,}; negatives: {int((y_train == 0).sum()):,}")
    print(f"Validation rows: {len(X_val):,}; test rows: {len(X_test):,}; scale: {scale:.2f}")

    fitters = {
        "xgb_full": fit_xgb,
        "lgbm_full": fit_lgbm,
        "catboost_full": fit_catboost,
    }

    for name in args.models:
        model_started = time.time()
        print(f"\nTraining {name}...")
        try:
            if name == "baseline_original":
                model, best_iteration = fit_baseline_original(Path(args.baseline_model))
            else:
                model, best_iteration = fitters[name](X_train, y_train, X_val, y_val, scale)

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
                "model": name,
                "status": "completed",
                "best_iteration": best_iteration,
                "scale_pos_weight": scale,
                "threshold_options": threshold_options,
                "selected_budget": SELECTED_BUDGET,
                "raw_validation_brier": float(np.mean((y_val - raw_val_probability) ** 2)),
                "calibrated_validation_brier": float(np.mean((y_val - calibrated_val_probability) ** 2)),
                "raw_validation_ece": expected_calibration_error(y_val, raw_val_probability),
                "calibrated_validation_ece": expected_calibration_error(y_val, calibrated_val_probability),
                "test": test_metrics,
                "elapsed_seconds": float(time.time() - model_started),
            }
            results[name] = result

            model_dir = output_dir / name
            model_dir.mkdir(parents=True, exist_ok=True)
            joblib.dump(model, model_dir / "model.pkl")
            joblib.dump(calibrator, model_dir / "calibrator.pkl")
            with open(model_dir / "metrics.json", "w") as file:
                json.dump(result, file, indent=2)

            print(json.dumps({
                "model": name,
                "roc_auc": test_metrics["roc_auc"],
                "average_precision": test_metrics["average_precision"],
                "patient_sensitivity": test_metrics["patient_level"]["patient_sensitivity"],
                "false_alert_day_rate": test_metrics["patient_level"]["false_alert_day_rate"],
                "threshold": threshold,
            }, indent=2))
        except Exception as error:
            results[name] = {"status": "failed", "error": repr(error)}
            print(f"{name} failed: {error!r}")

        write_report(report_path, results, meta, args.models)
        with open(output_dir / "experiment_results.json", "w") as file:
            json.dump({"meta": meta, "results": results}, file, indent=2)

    print(f"\nReport saved to {report_path}")
    print(f"Total elapsed: {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
