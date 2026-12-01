#!/usr/bin/env python3
"""Verify local Chroma RAG: embeddings, Chroma, retrieval, optional Gemini generation."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google import genai

from rag.config import (
    load_rag_config,
    rag_embedding_config_ready,
    rag_generation_config_ready,
)
from rag.embedding_service import create_embedding_service
from rag.vector_store import ChromaGuidelineStore

ADULT_QUERY = (
    "Sepsis adult patient HIGH risk SOFA 6 — Hour-1 Bundle, antibiotics, fluids, lactate."
)
PEDIATRIC_QUERY = (
    "Pediatric sepsis fluid resuscitation and antimicrobial therapy per SSC guidelines."
)
GENERAL_QUERY = "Surviving Sepsis Campaign implementation guide sepsis management."


async def _search(store, embedder, query: str, category: str | None, top_k: int, threshold: float):
    vec = await embedder.embed_query(query)
    return store.vector_search(
        query_embedding=vec,
        top_k=top_k,
        score_threshold=threshold,
        patient_category=category,
    )


async def run(generate: bool, skip_generation: bool) -> int:
    print("=== RAG verify (ChromaDB + local MiniLM) ===\n")
    cfg = load_rag_config()

    if not rag_embedding_config_ready(cfg):
        print("FAIL: embedding_provider must be 'local'")
        return 2

    print("Embedding config: OK")
    print(f"  provider={cfg.get('embedding_provider')}")
    print(f"  embedding_model={cfg.get('embedding_model')}")
    print(f"  embedding_dimension={cfg.get('embedding_dimension')}")
    print(f"  generation_model={cfg.get('generation_model')}")
    print(f"  chroma_dir={cfg.get('chroma_persist_directory')}")
    print(f"  collection={cfg.get('chroma_collection_name')}")

    gemini_ready = rag_generation_config_ready(cfg)
    if generate and not gemini_ready:
        print("\nGemini generation: SKIPPED (GEMINI_API_KEY not set)")
    elif gemini_ready:
        print("\nGemini generation: key present (use --generate to test LLM)")
    else:
        print("\nGemini generation: not configured")

    try:
        embedder = create_embedding_service(cfg)
    except Exception as exc:
        print(f"\nFAIL: could not load local embedding model: {exc}")
        return 5

    print(f"\nLocal model loaded on device={embedder.device}")

    probe_doc = embedder.embed_query_sync("test document embedding dimension check")
    probe_q = embedder.embed_query_sync("test query embedding dimension check")
    expected = int(cfg.get("embedding_dimension", 384))
    if len(probe_doc) != expected or len(probe_q) != expected:
        print(
            f"FAIL: embedding dims doc={len(probe_doc)} query={len(probe_q)} "
            f"expected {expected}"
        )
        return 6
    print(f"Embedding dimensions: document={len(probe_doc)} query={len(probe_q)} PASS")

    store = ChromaGuidelineStore.from_config(cfg)
    n = store.count_documents()
    print(f"\nChromaDB: count={n}")
    if n == 0:
        print("Collection empty — run: python -m rag.ingest_guidelines")
        store.close()
        return 3

    sample = store.get_sample_document()
    if sample:
        meta = sample.get("metadata") or {}
        print(f"Sample chunk_id={sample.get('chunk_id')}")
        print(f"  source={meta.get('source_file')} page={meta.get('page_number')}")
        print(f"  category={meta.get('patient_category')}")
        print(f"  embedding_model={meta.get('embedding_model')}")

    top_k = int(cfg.get("retrieval_top_k", 5))
    thresh = float(cfg.get("retrieval_score_threshold", 0.7))

    for label, query, cat in (
        ("adult", ADULT_QUERY, "adult"),
        ("pediatric", PEDIATRIC_QUERY, "pediatric"),
        ("general", GENERAL_QUERY, None),
    ):
        results = await _search(store, embedder, query, cat, top_k, 0.0)
        print(f"\nRetrieval [{label}]: {len(results)} hits (threshold 0 for diagnostic)")
        for i, r in enumerate(results[:3], 1):
            print(
                f"  {i}. {r['source_file']} p.{r['page_number']} "
                f"cat={r['patient_category']} score={r['relevance_score']:.3f}"
            )

    results = await _search(store, embedder, ADULT_QUERY, "adult", top_k, thresh)
    if not results:
        print(f"\nFAIL: no hits above threshold {thresh} for adult query")
        store.close()
        return 4

    print("\nEmbedding + retrieval PASS")

    if not generate or skip_generation or not gemini_ready:
        if generate and not gemini_ready:
            print("(Generation not run — configure GEMINI_API_KEY for LLM step)")
        else:
            print("(Use --generate for optional Gemini LLM check)")
        store.close()
        return 0

    print("\n--- Gemini generation verify ---")
    context = "\n\n".join(
        f"[{r['source_file']} p.{r['page_number']}]\n{r['text'][:600]}"
        for r in results[:3]
    )
    client = genai.Client(api_key=cfg["gemini_api_key"])
    prompt = f"""Educational prototype only — not clinical advice.

Patient context: {ADULT_QUERY}

Guideline excerpts:
{context}

Respond in JSON only:
{{"summary":"...","sources":[{{"file":"...","page":0}}],"insufficient_evidence":false}}
"""

    try:
        resp = await client.aio.models.generate_content(
            model=cfg.get("generation_model", "gemini-3.1-flash-lite"),
            contents=prompt,
        )
        text = (resp.text or "").strip()[:800]
        print("LLM output (truncated):")
        print(text)
        print("\nGemini generation PASS")
        store.close()
        return 0
    except Exception as exc:
        print(f"Gemini generation FAIL: {exc}")
        store.close()
        return 7


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--skip-generation", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.generate, args.skip_generation)))


if __name__ == "__main__":
    main()