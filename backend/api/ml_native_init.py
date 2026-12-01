"""
Initialize native ML libraries in a safe order.

On Python 3.14, loading XGBoost model pickles after PyTorch is imported can
SIGSEGV during joblib.load. Preload streaming ML artifacts before any torch import.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_preloaded = False


def preload_streaming_ml_artifacts(model_dir: str | Path = "ml/models/local") -> None:
    """Load XGBoost streaming artifacts once before PyTorch initializes."""
    global _preloaded
    if _preloaded:
        return

    model_path = Path(model_dir)
    try:
        import joblib

        joblib.load(model_path / "sepsis_model.pkl")
        joblib.load(model_path / "imputer.pkl")
        joblib.load(model_path / "label_encoder.pkl")
        with open(model_path / "feature_names.json") as f:
            names = json.load(f)
        if len(names) != 23:
            raise ValueError(f"Expected 23 features, got {len(names)}")

        _preloaded = True
        logger.debug("Preloaded streaming ML artifacts (XGBoost) before PyTorch")
    except Exception as exc:
        logger.warning(
            "Streaming ML preload failed (%s); MLPredictionModule may fail on startup",
            exc,
        )