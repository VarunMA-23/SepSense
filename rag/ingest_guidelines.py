"""
Ingest sepsis guideline PDFs into local ChromaDB.

  PDFs → pdfplumber → chunks → local MiniLM embeddings → Chroma upsert
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List

sys.path.append(str(Path(__file__).parent.parent))

from rag.config import (
    DEFAULT_EMBEDDING_MODEL,
    load_rag_config,
    rag_embedding_config_ready,
)
from rag.embedding_service import create_embedding_service
from rag.pdf_processor import SepsisGuidelineProcessor
from rag.vector_store import ChromaGuidelineStore, build_chunk_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest guideline PDFs into ChromaDB")
    parser.add_argument(
        "--clear",
        action="store_true",
        help="DESTRUCTIVE: delete and recreate the Chroma collection before ingest",
    )
    args = parser.parse_args()

    print("\n" + "=" * 60)
    print("Sepsis Guidelines Ingestion → ChromaDB (local embeddings)")
    print("=" * 60 + "\n")

    config = load_rag_config()
    if not rag_embedding_config_ready(config):
        print("❌ RAG embedding config invalid (expected embedding_provider=local).")
        return

    if args.clear:
        print("⚠️  --clear: will delete all vectors in the target Chroma collection.")

    print("✓ Configuration loaded")
    print(f"  Chroma path: {config.get('chroma_persist_directory')}")
    print(f"  Collection: {config.get('chroma_collection_name')}")
    print(f"  Embedding provider: {config.get('embedding_provider')}")
    print(f"  Embedding: {config.get('embedding_model', DEFAULT_EMBEDDING_MODEL)}")

    pdf_directory = Path(__file__).parent
    processor = SepsisGuidelineProcessor(
        chunk_size=int(config.get("chunk_size", 700)),
        overlap=int(config.get("chunk_overlap", 140)),
    )
    pdf_files = sorted(pdf_directory.glob("*.pdf"))
    if not pdf_files:
        print(f"❌ No PDF files in {pdf_directory}")
        return

    all_chunks: List[Dict] = []
    per_file_counts: Counter = Counter()
    print("\n[1/4] Processing PDFs...")
    for pdf_file in pdf_files:
        chunks = processor.process_pdf(str(pdf_file))
        all_chunks.extend(chunks)
        per_file_counts[pdf_file.name] = len(chunks)
        print(f"  {pdf_file.name}: {len(chunks)} chunks")

    if not all_chunks:
        print("❌ No text extracted from PDFs")
        return

    print(f"✓ Total chunks extracted: {len(all_chunks)}")

    print("\n[2/4] Generating local embeddings...")
    embedder = create_embedding_service(config)
    texts = [c["text"] for c in all_chunks]
    embeddings = embedder.embed_batch_sync(texts, batch_size=32)
    print(f"✓ Embeddings: {len(embeddings)} x {embedder.embedding_dimension}")
    print(f"  Inference device: {embedder.device}")

    documents = []
    for chunk, embedding in zip(all_chunks, embeddings):
        documents.append(
            {
                "chunk_id": build_chunk_id(chunk),
                "text": chunk["text"],
                "embedding": embedding,
                "source_file": chunk["source_file"],
                "page_number": chunk["page_number"],
                "chunk_index": chunk["chunk_index"],
                "patient_category": chunk["patient_category"],
            }
        )

    print("\n[3/4] Writing to ChromaDB...")
    store = ChromaGuidelineStore.from_config(config)
    before = store.count_documents()
    if args.clear:
        store.clear_collection()
        before = 0

    upserted = store.upsert_documents(documents)
    after = store.count_documents()
    print(f"✓ Upserted {upserted} chunks (collection count: {before} → {after})")

    print("\n[4/4] Summary")
    for name, count in per_file_counts.items():
        print(f"  {name}: {count} chunks extracted")
    print(f"  Collection total: {after}")
    print("\nRun: python -m rag.verify_pipeline")
    store.close()


if __name__ == "__main__":
    main()