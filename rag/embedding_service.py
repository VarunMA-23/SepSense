"""
Local sentence-transformer embeddings for ChromaDB RAG (no Gemini API).

Gemini is used only for recommendation generation elsewhere in the stack.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_EMBEDDING_DIMENSION = 384

_model_lock = threading.Lock()
_model_cache: Dict[str, Any] = {}


def _pick_device() -> str:
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except ImportError:
        pass
    return "cpu"


def _default_cache_dir() -> Path:
    root = Path(__file__).resolve().parent.parent
    cache = root / "_data" / "sentence_transformers_cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def get_sentence_transformer(
    model_name: str = DEFAULT_LOCAL_MODEL,
    cache_folder: Optional[Path] = None,
):
    """Load and cache the SentenceTransformer model (once per process)."""
    cache_folder = cache_folder or _default_cache_dir()
    with _model_lock:
        if model_name in _model_cache:
            return _model_cache[model_name]

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers is required for local embeddings. "
                "Install with: pip install sentence-transformers"
            ) from exc

        device = _pick_device()
        try:
            model = SentenceTransformer(
                model_name,
                cache_folder=str(cache_folder),
                device=device,
            )
        except OSError as exc:
            raise RuntimeError(
                f"Could not download or load embedding model '{model_name}'. "
                f"Check network access and cache directory {cache_folder}."
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"Failed to initialize embedding model '{model_name}'"
            ) from exc

        if getattr(model, "max_seq_length", 256) > 256:
            model.max_seq_length = 256

        _model_cache[model_name] = model
        dim = (
            model.get_embedding_dimension()
            if hasattr(model, "get_embedding_dimension")
            else model.get_sentence_embedding_dimension()
        )
        logger.info(
            "Loaded embedding model %s on %s (dim=%s)",
            model_name,
            device,
            dim,
        )
        return model


class LocalEmbeddingService:
    """384-d normalized embeddings via all-MiniLM-L6-v2."""

    def __init__(
        self,
        model_name: str = DEFAULT_LOCAL_MODEL,
        cache_folder: Optional[Path] = None,
    ):
        self.model_name = model_name
        self._cache_folder = cache_folder
        self._model = None
        self.embedding_dimension = DEFAULT_EMBEDDING_DIMENSION

    @property
    def device(self) -> str:
        model = self._ensure_model()
        return str(getattr(model, "device", "cpu"))

    def _ensure_model(self):
        if self._model is None:
            self._model = get_sentence_transformer(
                self.model_name, cache_folder=self._cache_folder
            )
            dim = (
                self._model.get_embedding_dimension()
                if hasattr(self._model, "get_embedding_dimension")
                else self._model.get_sentence_embedding_dimension()
            )
            self.embedding_dimension = int(dim)
        return self._model

    def _token_windows(self, text: str) -> List[str]:
        """Split text so no window silently truncates beyond max_seq_length."""
        model = self._ensure_model()
        tokenizer = model.tokenizer
        max_tokens = model.max_seq_length
        token_ids = tokenizer.encode(text, add_special_tokens=False)
        if len(token_ids) <= max_tokens:
            return [text]

        windows: List[str] = []
        stride = max(max_tokens - 32, max_tokens // 2)
        for start in range(0, len(token_ids), stride):
            piece = token_ids[start : start + max_tokens]
            if not piece:
                break
            windows.append(tokenizer.decode(piece, skip_special_tokens=True))
            if start + max_tokens >= len(token_ids):
                break
        return windows or [text[: max_tokens * 4]]

    def _encode_single(self, text: str) -> List[float]:
        model = self._ensure_model()
        parts = self._token_windows(text.strip())
        if len(parts) == 1:
            vec = model.encode(
                parts[0],
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            return vec.astype(np.float32).tolist()

        vectors = model.encode(
            parts,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        mean = np.mean(vectors, axis=0)
        norm = np.linalg.norm(mean)
        if norm > 0:
            mean = mean / norm
        return mean.astype(np.float32).tolist()

    def embed_query_sync(self, text: str) -> List[float]:
        return self._encode_single(text)

    def embed_documents(self, texts: List[str], batch_size: int = 32) -> List[List[float]]:
        if not texts:
            return []

        model = self._ensure_model()
        multi_part = [self._token_windows(t.strip()) for t in texts]
        flat: List[str] = []
        spans: List[tuple[int, int]] = []
        for parts in multi_part:
            start = len(flat)
            flat.extend(parts)
            spans.append((start, len(flat)))

        all_vecs: List[np.ndarray] = []
        for i in range(0, len(flat), batch_size):
            batch = flat[i : i + batch_size]
            encoded = model.encode(
                batch,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
                batch_size=min(batch_size, len(batch)),
            )
            all_vecs.extend(encoded)

        out: List[List[float]] = []
        for start, end in spans:
            if end == start:
                out.append([0.0] * self.embedding_dimension)
                continue
            if end - start == 1:
                out.append(all_vecs[start].astype(np.float32).tolist())
                continue
            mean = np.mean(np.stack(all_vecs[start:end]), axis=0)
            norm = np.linalg.norm(mean)
            if norm > 0:
                mean = mean / norm
            out.append(mean.astype(np.float32).tolist())
        return out

    def embed_batch_sync(
        self, texts: List[str], batch_size: int = 32, **_kwargs
    ) -> List[List[float]]:
        total_batches = (len(texts) - 1) // batch_size + 1 if texts else 0
        embeddings: List[List[float]] = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            batch_num = i // batch_size + 1
            print(
                f"Processing batch {batch_num}/{total_batches} "
                f"({len(batch)} texts, local MiniLM)"
            )
            embeddings.extend(self.embed_documents(batch, batch_size=batch_size))
        return embeddings

    async def embed_query(self, text: str) -> List[float]:
        return await asyncio.to_thread(self.embed_query_sync, text)

    async def embed_text(self, text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> List[float]:
        return await self.embed_query(text)

    def embed_text_sync(self, text: str) -> List[float]:
        return self.embed_query_sync(text)


def create_embedding_service(config: Dict[str, Any]) -> LocalEmbeddingService:
    provider = (config.get("embedding_provider") or "local").lower()
    if provider != "local":
        raise ValueError(
            f"Unsupported embedding_provider={provider!r}; only 'local' is supported."
        )
    model_name = config.get("embedding_model", DEFAULT_LOCAL_MODEL)
    return LocalEmbeddingService(model_name=model_name)


# Backward-compatible alias for existing imports
GeminiEmbeddingService = LocalEmbeddingService