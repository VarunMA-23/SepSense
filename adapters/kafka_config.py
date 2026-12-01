"""Shared Kafka configuration loading (JSON, env, PLAINTEXT-safe)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = "_data/kafka_config.json"


def _resolve_config_path(config_path: str) -> Path | None:
    candidates = [
        Path(config_path),
        Path("..") / config_path,
        Path(__file__).resolve().parent.parent / config_path,
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def load_kafka_settings(config_path: str = DEFAULT_CONFIG_PATH) -> dict[str, str]:
    """Load bootstrap and security settings from env (preferred) or JSON file."""
    bootstrap = os.getenv("SEPSENSE_KAFKA_BOOTSTRAP_SERVERS", "").strip()
    if bootstrap:
        return {
            "bootstrap_servers": bootstrap,
            "sasl_username": os.getenv("SEPSENSE_KAFKA_SASL_USERNAME", "") or "",
            "sasl_password": os.getenv("SEPSENSE_KAFKA_SASL_PASSWORD", "") or "",
            "sasl_mechanism": os.getenv("SEPSENSE_KAFKA_SASL_MECHANISM", "PLAIN"),
            "security_protocol": os.getenv("SEPSENSE_KAFKA_SECURITY_PROTOCOL", "SASL_SSL"),
        }

    path = _resolve_config_path(config_path)
    if not path:
        raise FileNotFoundError(
            f"Kafka config not found. Set SEPSENSE_KAFKA_* env vars or place {config_path}"
        )

    with open(path) as f:
        data = json.load(f)
    return {
        "bootstrap_servers": data.get("bootstrap_servers", ""),
        "sasl_username": data.get("sasl_username", "") or "",
        "sasl_password": data.get("sasl_password", "") or "",
        "sasl_mechanism": data.get("sasl_mechanism", "PLAIN"),
        "security_protocol": data.get("security_protocol", "SASL_SSL"),
    }


def clean_bootstrap_servers(raw: str) -> str:
    clean = raw
    for prefix in (
        "SASL_SSL://",
        "sasl_ssl://",
        "SSL://",
        "ssl://",
        "PLAINTEXT://",
        "plaintext://",
    ):
        if clean.startswith(prefix):
            return clean[len(prefix) :]
    return clean


def build_producer_conf(settings: dict[str, str], client_id: str) -> dict[str, Any]:
    conf: dict[str, Any] = {
        "bootstrap.servers": clean_bootstrap_servers(settings["bootstrap_servers"]),
        "security.protocol": settings["security_protocol"],
        "client.id": client_id,
        "socket.timeout.ms": 60000,
        "linger.ms": 50,
        "batch.size": 65536,
        "log_level": 4,
    }
    protocol = settings["security_protocol"].upper()
    if protocol in {"SASL_SSL", "SASL_PLAINTEXT"}:
        conf["sasl.mechanism"] = settings["sasl_mechanism"]
        conf["sasl.username"] = settings["sasl_username"]
        conf["sasl.password"] = settings["sasl_password"]
    return conf


def build_consumer_conf(
    settings: dict[str, str],
    group_id: str,
    *,
    log_level: int = 4,
) -> dict[str, Any]:
    offset_reset = os.environ.get("SEPSENSE_KAFKA_OFFSET_RESET", "").strip().lower()
    if offset_reset not in ("earliest", "latest"):
        offset_reset = str(settings.get("consumer_offset_reset", "earliest")).lower()
    if offset_reset not in ("earliest", "latest"):
        offset_reset = "earliest"
    conf: dict[str, Any] = {
        "bootstrap.servers": clean_bootstrap_servers(settings["bootstrap_servers"]),
        "security.protocol": settings["security_protocol"],
        "group.id": group_id,
        "auto.offset.reset": offset_reset,
        "enable.auto.commit": True,
        "log_level": log_level,
    }
    protocol = settings["security_protocol"].upper()
    if protocol in {"SASL_SSL", "SASL_PLAINTEXT"}:
        conf["sasl.mechanism"] = settings["sasl_mechanism"]
        conf["sasl.username"] = settings["sasl_username"]
        conf["sasl.password"] = settings["sasl_password"]
    return conf