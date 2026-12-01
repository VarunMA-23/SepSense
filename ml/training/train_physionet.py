import argparse
import json
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    classification_report,
    confusion_matrix,
    precision_recall_curve,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split

ROOT = Path(__file__).resolve().parents[2]
DATA_PATH = ROOT / "archive" / "Dataset.csv"
OUTPUT_DIR = ROOT / "ml" / "models" / "physionet"

RAW_COLS = [
    "HR", "O2Sat", "Temp", "SBP", "MAP", "DBP", "Resp", "EtCO2",
    "BaseExcess", "HCO3", "FiO2", "pH", "PaCO2", "SaO2", "AST", "BUN",
    "Alkalinephos", "Calcium", "Chloride", "Creatinine", "Bilirubin_direct",
    "Glucose", "Lactate", "Magnesium", "Phosphate", "Potassium",
    "Bilirubin_total", "TroponinI", "Hct", "Hgb", "PTT", "WBC",
    "Fibrinogen", "Platelets",
]
CORE_COLS = [
    "HR", "O2Sat", "Temp", "SBP", "MAP", "DBP", "Resp", "BaseExcess",
    "HCO3", "pH", "PaCO2", "Creatinine", "Bilirubin_total", "Lactate",
    "Hct", "Hgb", "WBC", "Platelets",
]
STATIC_COLS = ["Age", "Gender", "Unit1", "Unit2", "HospAdmTime", "ICULOS"]
SEED = 42


def load_data(data_path: Path, limit_patients: int | None) -> pd.DataFrame:
    numeric_cols = ["Hour", *RAW_COLS, *STATIC_COLS]
    dtypes = {col: "float32" for col in numeric_cols}
    dtypes["Patient_ID"] = "int32"
    dtypes["SepsisLabel"] = "int8"
    usecols = ["Hour", *RAW_COLS, *STATIC_COLS, "SepsisLabel", "Patient_ID"]

    df = pd.read_csv(data_path, usecols=usecols, dtype=dtypes)
    df = df.sort_values(["Patient_ID", "Hour"], kind="mergesort").reset_index(drop=True)

    if limit_patients:
        patient_ids = df["Patient_ID"].drop_duplicates().head(limit_patients)
        df = df[df["Patient_ID"].isin(patient_ids)].reset_index(drop=True)

    df["group_id"] = df["Patient_ID"].ne(df["Patient_ID"].shift()).cumsum().astype("int32")
    return df


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    feature_data = {}
    for col in STATIC_COLS:
        feature_data[col] = df[col]
    for col in RAW_COLS:
        feature_data[col] = df[col]

    group_id = df["group_id"]

    for col in CORE_COLS:
        values = df[col]
        filled = values.fillna(0.0).astype("float32")
        observed = values.notna().astype("float32")
        running_sum = filled.groupby(group_id).cumsum().astype("float32")
        running_count = observed.groupby(group_id).cumsum().astype("float32")
        sum_shift6 = running_sum.groupby(group_id).shift(6).fillna(0.0)
        sum_shift24 = running_sum.groupby(group_id).shift(24).fillna(0.0)
        count_shift6 = running_count.groupby(group_id).shift(6).fillna(0.0)
        count_shift24 = running_count.groupby(group_id).shift(24).fillna(0.0)

        count6 = running_count - count_shift6
        count24 = running_count - count_shift24
        feature_data[f"{col}_mean_6"] = ((running_sum - sum_shift6) / count6.replace(0.0, np.nan)).astype("float32")
        feature_data[f"{col}_mean_24"] = ((running_sum - sum_shift24) / count24.replace(0.0, np.nan)).astype("float32")
        feature_data[f"{col}_count_6"] = count6.astype("float32")
        feature_data[f"{col}_count_24"] = count24.astype("float32")
        feature_data[f"{col}_delta"] = (values - values.groupby(group_id).shift(1)).astype("float32")

    return pd.DataFrame(feature_data, index=df.index)


def build_early_warning_target(df: pd.DataFrame, horizon: int = 6) -> np.ndarray:
    labels = np.zeros(len(df), dtype=np.int8)
    sepsis = df["SepsisLabel"].to_numpy()
    valid = np.ones(len(df), dtype=bool)

    for _, positions in df.groupby("group_id", sort=False).indices.items():
        start = int(positions[0])
        end = int(positions[-1]) + 1
        patient_sepsis = sepsis[start:end] == 1
        if not patient_sepsis.any():
            continue
        onset = int(np.flatnonzero(patient_sepsis)[0])
        valid[start:end] = np.arange(end - start) < onset
        positive_start = start + max(0, onset - horizon)
        labels[positive_start:start + onset] = 1

    labels[~valid] = -1
    return labels


def metrics_at_threshold(y_true: np.ndarray, probability: np.ndarray, threshold: float) -> dict:
    prediction = (probability >= threshold).astype(np.int8)
    tn, fp, fn, tp = confusion_matrix(y_true, prediction, labels=[0, 1]).ravel()
    report = classification_report(y_true, prediction, output_dict=True, zero_division=0)

    return {
        "threshold": float(threshold),
        "roc_auc": float(roc_auc_score(y_true, probability)),
        "average_precision": float(average_precision_score(y_true, probability)),
        "brier_score": float(brier_score_loss(y_true, probability)),
        "accuracy": float(report["accuracy"]),
        "precision": float(report["1"]["precision"]),
        "recall": float(report["1"]["recall"]),
        "f1": float(report["1"]["f1-score"]),
        "specificity": float(tn / (tn + fp)) if tn + fp else 0.0,
        "false_positive_rate": float(fp / (tn + fp)) if tn + fp else 0.0,
        "true_positive_rate": float(tp / (tp + fn)) if tp + fn else 0.0,
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "tp": int(tp),
        "support": int(len(y_true)),
        "positive_support": int(tp + fn),
    }


def best_threshold(y_true: np.ndarray, probability: np.ndarray) -> float:
    precision, recall, thresholds = precision_recall_curve(y_true, probability)
    precision = precision[:-1]
    recall = recall[:-1]
    f1 = 2 * precision * recall / (precision + recall + 1e-12)
    return float(thresholds[int(np.argmax(f1))])


def patient_level_metrics(patient_ids: np.ndarray, y_true: np.ndarray, prediction: np.ndarray) -> dict:
    data = pd.DataFrame({"patient_id": patient_ids, "y": y_true, "prediction": prediction})
    grouped = data.groupby("patient_id").agg(has_window=("y", "max"), any_alert=("prediction", "max"))
    positive = grouped[grouped["has_window"] == 1]
    negative = grouped[grouped["has_window"] == 0]

    return {
        "positive_patients": int(len(positive)),
        "negative_patients": int(len(negative)),
        "patient_sensitivity": float(positive["any_alert"].mean()) if len(positive) else 0.0,
        "patient_false_alert_rate": float(negative["any_alert"].mean()) if len(negative) else 0.0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Train PhysioNet 2019 sepsis early-warning model")
    parser.add_argument("--data-path", type=str, default=str(DATA_PATH))
    parser.add_argument("--output-dir", type=str, default=str(OUTPUT_DIR))
    parser.add_argument("--limit-patients", type=int, default=None)
    parser.add_argument("--negative-ratio", type=int, default=10)
    parser.add_argument("--n-estimators", type=int, default=600)
    args = parser.parse_args()

    started = time.time()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    print("Loading PhysioNet hourly dataset...")
    df = load_data(Path(args.data_path), args.limit_patients)
    print(f"Rows: {len(df):,}; patients: {df['Patient_ID'].nunique():,}")

    print("Building temporal features...")
    features = build_features(df)
    labels = build_early_warning_target(df)
    usable = labels >= 0
    X = features.loc[usable].reset_index(drop=True)
    y = labels[usable]
    patient_ids = df.loc[usable, "Patient_ID"].to_numpy()
    hours = df.loc[usable, "Hour"].to_numpy()

    print(f"Usable pre-onset rows: {len(y):,}; positives: {int(y.sum()):,} ({y.mean():.4%})")
    print(f"Features: {len(X.columns):,}")

    patient_summary = pd.DataFrame({"patient_id": patient_ids, "y": y}).groupby("patient_id")["y"].max()
    all_patients = patient_summary.index.to_numpy()
    stratify = patient_summary.loc[all_patients].to_numpy()

    trainval_patients, test_patients = train_test_split(
        all_patients, test_size=0.20, random_state=SEED, stratify=stratify
    )
    train_patients, val_patients = train_test_split(
        trainval_patients, test_size=0.25, random_state=SEED,
        stratify=patient_summary.loc[trainval_patients].to_numpy()
    )

    train_positions = np.flatnonzero(np.isin(patient_ids, train_patients))
    val_positions = np.flatnonzero(np.isin(patient_ids, val_patients))
    test_positions = np.flatnonzero(np.isin(patient_ids, test_patients))

    rng = np.random.default_rng(SEED)
    train_y = y[train_positions]
    positive_positions = np.flatnonzero(train_y == 1)
    negative_positions = np.flatnonzero(train_y == 0)
    sampled_negative_positions = rng.choice(
        negative_positions,
        size=min(len(negative_positions), len(positive_positions) * args.negative_ratio),
        replace=False,
    )
    sampled_positions = np.sort(np.concatenate([positive_positions, sampled_negative_positions]))
    train_positions = train_positions[sampled_positions]
    train_y = y[train_positions]

    X_train = X.iloc[train_positions]
    X_val = X.iloc[val_positions]
    X_test = X.iloc[test_positions]
    y_val = y[val_positions]
    y_test = y[test_positions]

    print(f"Train rows: {len(X_train):,} (positives {int(train_y.sum()):,})")
    print(f"Validation rows: {len(X_val):,} (positives {int(y_val.sum()):,})")
    print(f"Test rows: {len(X_test):,} (positives {int(y_test.sum()):,})")
    print(f"Train negative:positive ratio after sampling: {(len(train_y) - train_y.sum()) / train_y.sum():.1f}:1")

    model = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="aucpr",
        tree_method="hist",
        n_estimators=args.n_estimators,
        learning_rate=0.08,
        max_depth=6,
        min_child_weight=3,
        subsample=0.85,
        colsample_bytree=0.8,
        reg_lambda=2.0,
        scale_pos_weight=float((len(train_y) - train_y.sum()) / train_y.sum()),
        early_stopping_rounds=40,
        random_state=SEED,
        n_jobs=-1,
    )

    print("Training XGBoost...")
    model.fit(X_train, train_y, eval_set=[(X_val, y_val)], verbose=False)
    best_iteration = int(model.best_iteration or args.n_estimators)
    print(f"Best iteration: {best_iteration}")

    validation_probability = model.predict_proba(X_val)[:, 1]
    threshold = best_threshold(y_val, validation_probability)
    validation_metrics = metrics_at_threshold(y_val, validation_probability, threshold)

    test_probability = model.predict_proba(X_test)[:, 1]
    test_metrics = metrics_at_threshold(y_test, test_probability, threshold)
    test_metrics["patient_level"] = patient_level_metrics(
        patient_ids[test_positions], y_test, (test_probability >= threshold).astype(np.int8)
    )
    test_metrics["default_threshold_0_5"] = metrics_at_threshold(y_test, test_probability, 0.5)

    importance = model.get_booster().get_score(importance_type="gain")
    if all(key in X.columns for key in importance):
        importance_pairs = [(key, value) for key, value in importance.items()]
    else:
        importance_pairs = [(X.columns[int(key[1:])], value) for key, value in importance.items()]
    importance_df = pd.DataFrame(
        sorted(importance_pairs, key=lambda item: item[1], reverse=True),
        columns=["feature", "gain"],
    )

    metrics = {
        "dataset": str(Path(args.data_path)),
        "target": "sepsis onset within next 6 hours, pre-onset rows only",
        "split": "patient-group train/validation/test 60/20/20",
        "rows": {
            "loaded": int(len(df)),
            "usable": int(len(y)),
            "train": int(len(X_train)),
            "validation": int(len(X_val)),
            "test": int(len(X_test)),
        },
        "class_counts": {
            "usable_positive": int(y.sum()),
            "usable_negative": int((y == 0).sum()),
            "train_positive": int(train_y.sum()),
            "train_negative": int((train_y == 0).sum()),
            "validation_positive": int(y_val.sum()),
            "test_positive": int(y_test.sum()),
        },
        "best_iteration": best_iteration,
        "validation": validation_metrics,
        "test": test_metrics,
        "feature_count": int(len(X.columns)),
        "elapsed_seconds": float(time.time() - started),
    }

    joblib.dump(model, output_dir / "sepsis_early_warning_model.pkl")
    with open(output_dir / "feature_names.json", "w") as file:
        json.dump(list(X.columns), file, indent=2)
    with open(output_dir / "metrics.json", "w") as file:
        json.dump(metrics, file, indent=2)
    importance_df.to_csv(output_dir / "feature_importance.csv", index=False)

    print("\nEVALUATION RESULTS")
    print(json.dumps(metrics, indent=2))
    print(f"\nArtifacts saved to {output_dir}")
    print(f"Elapsed: {metrics['elapsed_seconds']:.1f}s")


if __name__ == "__main__":
    main()
