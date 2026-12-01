"""
Local ChromaDB vector store for sepsis guideline RAG.

Uses explicit local embeddings (384-d MiniLM); Chroma does not run its own embedder.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import chromadb
from chromadb.config import Settings as ChromaSettings

from .config import (
    DEFAULT_COLLECTION,
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PERSIST_DIR,
)

logger = logging.getLogger(__name__)


def build_chunk_id(chunk: Dict[str, Any]) -> str:
    """Deterministic ID — matches ingestion (`ingest_guidelines._chunk_id`)."""
    import hashlib

    key = (
        f"{chunk['source_file']}|{chunk['page_number']}|"
        f"{chunk['chunk_index']}|{hashlib.sha256(chunk['text'].encode()).hexdigest()[:16]}"
    )
    return hashlib.sha256(key.encode()).hexdigest()


class ChromaGuidelineStore:
    """Persistent local vector store backed by ChromaDB."""

    def __init__(
        self,
        persist_directory: str | Path = DEFAULT_PERSIST_DIR,
        collection_name: str = DEFAULT_COLLECTION,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
    ):
        self.persist_directory = Path(persist_directory)
        self.persist_directory.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self.embedding_model = embedding_model
        self.embedding_dimension = embedding_dimension

        self._client = chromadb.PersistentClient(
            path=str(self.persist_directory),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self._collection = self._get_or_create_collection()
        logger.info(
            "ChromaDB ready at %s collection=%s (n=%s)",
            self.persist_directory,
            collection_name,
            self.count_documents(),
        )

    def _get_or_create_collection(self):
        meta = {
            "hnsw:space": "cosine",
            "embedding_model": self.embedding_model,
            "embedding_dimension": self.embedding_dimension,
        }
        try:
            existing = self._client.get_collection(self.collection_name)
            stored_model = (existing.metadata or {}).get("embedding_model")
            if stored_model and stored_model != self.embedding_model:
                raise ValueError(
                    f"Chroma collection '{self.collection_name}' was built with "
                    f"embedding_model={stored_model}, expected {self.embedding_model}. "
                    "Use a new collection or re-ingest with --clear."
                )
            return existing
        except Exception:
            pass
        return self._client.get_or_create_collection(
            name=self.collection_name,
            metadata=meta,
        )

    @classmethod
    def from_config(cls, config: Dict[str, Any]) -> "ChromaGuidelineStore":
        return cls(
            persist_directory=config.get("chroma_persist_directory", DEFAULT_PERSIST_DIR),
            collection_name=config.get("chroma_collection_name", DEFAULT_COLLECTION),
            embedding_model=config.get("embedding_model", DEFAULT_EMBEDDING_MODEL),
            embedding_dimension=int(
                config.get("embedding_dimension", DEFAULT_EMBEDDING_DIMENSION)
            ),
        )

    def count_documents(self) -> int:
        return self._collection.count()

    def upsert_documents(self, documents: List[Dict[str, Any]], batch_size: int = 100) -> int:
        if not documents:
            return 0
        total = 0
        for i in range(0, len(documents), batch_size):
            batch = documents[i : i + batch_size]
            ids = [d["chunk_id"] for d in batch]
            embeddings = [d["embedding"] for d in batch]
            texts = [d["text"] for d in batch]
            metadatas = [
                {
                    "source_file": d["source_file"],
                    "page_number": int(d["page_number"]),
                    "chunk_index": int(d["chunk_index"]),
                    "patient_category": d["patient_category"],
                    "embedding_model": self.embedding_model,
                }
                for d in batch
            ]
            self._collection.upsert(
                ids=ids,
                embeddings=embeddings,
                documents=texts,
                metadatas=metadatas,
            )
            total += len(batch)
        return total

    def vector_search(
        self,
        query_embedding: List[float],
        top_k: int = 5,
        score_threshold: float = 0.7,
        patient_category: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if len(query_embedding) != self.embedding_dimension:
            raise ValueError(
                f"Query embedding dim {len(query_embedding)} != "
                f"expected {self.embedding_dimension}"
            )

        where: Optional[Dict] = None
        if patient_category:
            where = {
                "$or": [
                    {"patient_category": patient_category},
                    {"patient_category": "general"},
                ]
            }

        kwargs: Dict[str, Any] = {
            "query_embeddings": [query_embedding],
            "n_results": top_k,
            "include": ["documents", "metadatas", "distances"],
        }
        if where is not None:
            kwargs["where"] = where

        raw = self._collection.query(**kwargs)

        results: List[Dict[str, Any]] = []
        if not raw or not raw.get("ids") or not raw["ids"][0]:
            return results

        for doc_id, text, meta, dist in zip(
            raw["ids"][0],
            raw["documents"][0],
            raw["metadatas"][0],
            raw["distances"][0],
        ):
            relevance = max(0.0, 1.0 - float(dist))
            if relevance < score_threshold:
                continue
            results.append(
                {
                    "text": text,
                    "source_file": meta.get("source_file", "unknown"),
                    "page_number": int(meta.get("page_number", 0)),
                    "chunk_index": int(meta.get("chunk_index", 0)),
                    "patient_category": meta.get("patient_category", "unknown"),
                    "relevance_score": relevance,
                    "chunk_id": doc_id,
                }
            )
        return results

    def clear_collection(self) -> None:
        name = self.collection_name
        self._client.delete_collection(name)
        self._collection = self._get_or_create_collection()
        logger.warning("Cleared Chroma collection %s", name)

    def get_sample_document(self) -> Optional[Dict[str, Any]]:
        if self.count_documents() == 0:
            return None
        peek = self._collection.peek(limit=1)
        if not peek["ids"]:
            return None
        return {
            "chunk_id": peek["ids"][0],
            "text": peek["documents"][0] if peek.get("documents") else "",
            "metadata": peek["metadatas"][0] if peek.get("metadatas") else {},
        }

    def close(self) -> None:
        """No persistent connection to tear down."""
        pass