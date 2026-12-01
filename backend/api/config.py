"""
Configuration management for Sepsense Backend API

Loads Kafka credentials and application settings from environment
or configuration files.
"""

import json
import logging
import os
from pathlib import Path
from typing import List
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Application settings"""

    # Kafka Configuration
    kafka_bootstrap_servers: str = ""
    kafka_sasl_username: str = ""
    kafka_sasl_password: str = ""
    kafka_sasl_mechanism: str = "PLAIN"
    kafka_security_protocol: str = "SASL_SSL"
    kafka_topic: str = "hospital-admissions"
    kafka_group_id: str = "sepsense-dashboard-consumer-v2"  # Changed to force fresh start

    # Application Settings
    cors_origins: List[str] = ["*"]  # Allow all origins (can be restricted via env var)
    max_recent_admissions: int = 50

    # RAG (local ChromaDB + Gemini)
    gemini_api_key: str = ""
    rag_enabled: bool = True
    rag_probability_threshold: float = 0.5
    chroma_persist_directory: str = "_data/chroma_db"
    chroma_collection_name: str = "sepsis_guidelines_minilm"
    embedding_provider: str = "local"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimension: int = 384
    generation_model: str = "gemini-3.1-flash-lite"
    retrieval_top_k: int = 5
    retrieval_score_threshold: float = 0.7

    # Environment
    environment: str = "development"

    class Config:
        env_prefix = "SEPSENSE_"
        case_sensitive = False

    @classmethod
    def load_from_kafka_config(cls, config_path: str = "_data/kafka_config.json"):
        """Load Kafka configuration from JSON file"""

        # Try multiple paths to find the config file
        # 1. Relative to current directory (when running from Sepsense/)
        # 2. Relative to backend directory (when running from Sepsense/backend)
        # 3. Relative to this file's location

        possible_paths = [
            Path(config_path),                                    # _data/kafka_config.json
            Path("..") / config_path,                            # ../_data/kafka_config.json
            Path(__file__).parent.parent.parent / config_path,   # Sepsense/_data/kafka_config.json
        ]

        config_file = None
        for path in possible_paths:
            if path.exists():
                config_file = path
                break

        if not config_file:
            raise FileNotFoundError(
                f"Kafka config not found. Tried: {[str(p) for p in possible_paths]}. "
                "Place your Kafka credentials in _data/kafka_config.json (see README)."
            )

        with open(config_file) as f:
            kafka_config = json.load(f)

        # Try to load RAG config (optional)
        rag_config_path = "_data/rag_config.json"
        rag_possible_paths = [
            Path(rag_config_path),
            Path("..") / rag_config_path,
            Path(__file__).parent.parent.parent / rag_config_path,
        ]

        rag_settings = {}
        for path in rag_possible_paths:
            if path.exists():
                with open(path) as f:
                    rag_config = json.load(f)
                    rag_settings = {
                        k: rag_config[k]
                        for k in (
                            "gemini_api_key",
                            "rag_enabled",
                            "rag_probability_threshold",
                            "chroma_persist_directory",
                            "chroma_collection_name",
                            "embedding_provider",
                            "embedding_model",
                            "embedding_dimension",
                            "generation_model",
                            "retrieval_top_k",
                            "retrieval_score_threshold",
                        )
                        if k in rag_config
                    }
                break

        try:
            from rag.config import load_rag_config

            merged = load_rag_config()
            for key in (
                "gemini_api_key",
                "rag_enabled",
                "rag_probability_threshold",
                "chroma_persist_directory",
                "chroma_collection_name",
                "embedding_provider",
                "embedding_model",
                "embedding_dimension",
                "generation_model",
                "retrieval_top_k",
                "retrieval_score_threshold",
            ):
                if key in merged and merged[key] not in (None, ""):
                    rag_settings[key] = merged[key]
        except Exception as exc:
            logger.debug("RAG env merge skipped: %s", exc)

        # Map JSON config to Settings
        return cls(
            kafka_bootstrap_servers=kafka_config.get("bootstrap_servers", ""),
            kafka_sasl_username=kafka_config.get("sasl_username", ""),
            kafka_sasl_password=kafka_config.get("sasl_password", ""),
            kafka_sasl_mechanism=kafka_config.get("sasl_mechanism", "PLAIN"),
            kafka_security_protocol=kafka_config.get("security_protocol", "SASL_SSL"),
            **rag_settings,
        )


# Global settings instance
def get_settings() -> Settings:
    """Get settings instance - loads from JSON in dev, env vars in prod"""

    # When PORT is set, read settings from environment variables
    if os.getenv("PORT"):
        base = Settings()
    else:
        # Development: load from _data/kafka_config.json when available
        try:
            base = Settings.load_from_kafka_config()
        except FileNotFoundError as exc:
            logger.warning("%s Falling back to environment settings.", exc)
            base = Settings()

    try:
        from rag.config import load_rag_config

        merged = load_rag_config()
        return base.model_copy(
            update={
                k: merged[k]
                for k in (
                    "gemini_api_key",
                    "rag_enabled",
                    "rag_probability_threshold",
                    "chroma_persist_directory",
                    "chroma_collection_name",
                    "embedding_provider",
                    "embedding_model",
                    "embedding_dimension",
                    "generation_model",
                    "retrieval_top_k",
                    "retrieval_score_threshold",
                )
                if k in merged and (merged[k] is not None and merged[k] != "")
            }
        )
    except Exception as exc:
        logger.debug("RAG settings merge failed: %s", exc)
        return base


settings = get_settings()
