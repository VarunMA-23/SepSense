"""
RAG configuration: local embeddings + ChromaDB; Gemini for generation only.

Secrets via `.env.local` or `_data/rag_config.json` (gitignored). Never log values.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_PERSIST_DIR = "_data/chroma_db"
DEFAULT_COLLECTION = "sepsis_guidelines_minilm"
DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_GENERATION_MODEL = "gemini-3.1-flash-lite"
DEFAULT_GROQ_GENERATION_MODEL = "openai/gpt-oss-20b"
DEFAULT_EMBEDDING_DIMENSION = 384
DEFAULT_EMBEDDING_PROVIDER = "local"
DEFAULT_CHUNK_SIZE = 700
DEFAULT_CHUNK_OVERLAP = 140


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_dotenv_files() -> None:
    try:
        from dotenv import load_dotenv

        root = _repo_root()
        load_dotenv(root / ".env.local")
        load_dotenv(root / ".env")
    except ImportError:
        pass


def _read_json_config() -> Dict[str, Any]:
    for path in (
        _repo_root() / "_data" / "rag_config.json",
        Path("_data/rag_config.json"),
    ):
        if path.exists():
            with open(path) as f:
                return json.load(f)
    return {}


def _apply_env_overrides(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(cfg)

    gemini = os.getenv("SEPSENSE_GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY")
    groq = os.getenv("GROQ_API_KEY") or os.getenv("SEPSENSE_GROQ_API_KEY")
    if gemini:
        if str(gemini).startswith("gsk_"):
            groq = groq or gemini
        else:
            out["gemini_api_key"] = gemini
    if groq:
        out["groq_api_key"] = groq

    provider = os.getenv("RAG_GENERATION_PROVIDER", "").strip().lower()
    if provider:
        out["generation_provider"] = provider
    elif groq and not out.get("gemini_api_key"):
        out["generation_provider"] = "groq"
    elif out.get("gemini_api_key"):
        out["generation_provider"] = out.get("generation_provider") or "gemini"

    for json_key, env_key in (
        ("chroma_persist_directory", "CHROMA_PERSIST_DIRECTORY"),
        ("chroma_collection_name", "CHROMA_COLLECTION_NAME"),
        ("embedding_model", "RAG_EMBEDDING_MODEL"),
        ("embedding_provider", "RAG_EMBEDDING_PROVIDER"),
        ("generation_model", "RAG_GENERATION_MODEL"),
        ("retrieval_top_k", "RAG_RETRIEVAL_TOP_K"),
        ("retrieval_score_threshold", "RAG_SCORE_THRESHOLD"),
    ):
        val = os.getenv(env_key)
        if val is not None and val != "":
            if json_key in ("retrieval_top_k",):
                out[json_key] = int(val)
            elif json_key == "retrieval_score_threshold":
                out[json_key] = float(val)
            else:
                out[json_key] = val

    dim = os.getenv("RAG_EMBEDDING_DIMENSION")
    if dim:
        out["embedding_dimension"] = int(dim)

    if os.getenv("SEPSENSE_RAG_ENABLED") is not None:
        out["rag_enabled"] = os.getenv("SEPSENSE_RAG_ENABLED", "").lower() in (
            "1",
            "true",
            "yes",
        )
    if os.getenv("SEPSENSE_RAG_PROBABILITY_THRESHOLD"):
        out["rag_probability_threshold"] = float(
            os.getenv("SEPSENSE_RAG_PROBABILITY_THRESHOLD")
        )

    return out


def load_rag_config() -> Dict[str, Any]:
    _load_dotenv_files()
    cfg = _apply_env_overrides(_read_json_config())
    cfg.setdefault("chroma_persist_directory", DEFAULT_PERSIST_DIR)
    cfg.setdefault("chroma_collection_name", DEFAULT_COLLECTION)
    cfg.setdefault("embedding_provider", DEFAULT_EMBEDDING_PROVIDER)
    cfg.setdefault("embedding_model", DEFAULT_EMBEDDING_MODEL)
    if not cfg.get("generation_provider"):
        cfg["generation_provider"] = (
            "groq" if cfg.get("groq_api_key") and not cfg.get("gemini_api_key") else "gemini"
        )
    if cfg.get("generation_provider") == "groq":
        cfg.setdefault("generation_model", DEFAULT_GROQ_GENERATION_MODEL)
    else:
        cfg.setdefault("generation_model", DEFAULT_GENERATION_MODEL)
    cfg.setdefault("embedding_dimension", DEFAULT_EMBEDDING_DIMENSION)
    cfg.setdefault("rag_enabled", True)
    cfg.setdefault("rag_probability_threshold", 0.5)
    cfg.setdefault("retrieval_top_k", 5)
    cfg.setdefault("retrieval_score_threshold", 0.7)
    cfg.setdefault("chunk_size", DEFAULT_CHUNK_SIZE)
    cfg.setdefault("chunk_overlap", DEFAULT_CHUNK_OVERLAP)
    return cfg


def rag_embedding_config_ready(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Local embeddings do not require a Gemini API key."""
    cfg = cfg or load_rag_config()
    return (cfg.get("embedding_provider") or DEFAULT_EMBEDDING_PROVIDER) == "local"


def rag_generation_config_ready(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """LLM generation requires Groq or Gemini credentials."""
    cfg = cfg or load_rag_config()
    if cfg.get("groq_api_key"):
        return True
    return bool(cfg.get("gemini_api_key"))


def rag_config_is_complete(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Full live RAG (retrieve + generate) needs Gemini; embeddings alone do not."""
    return rag_generation_config_ready(cfg)


def example_rag_config_path() -> Path:
    return _repo_root() / "config" / "rag_config.example.json"
