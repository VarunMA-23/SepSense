import tempfile
from pathlib import Path

from rag.vector_store import ChromaGuidelineStore, build_chunk_id


def test_upsert_idempotent():
  with tempfile.TemporaryDirectory() as tmp:
        store = ChromaGuidelineStore(
            persist_directory=tmp, collection_name="test_guidelines"
        )
        chunk = {
            "source_file": "t.pdf",
            "page_number": 1,
            "chunk_index": 0,
            "text": "Hour-1 bundle lactate fluids",
            "patient_category": "adult",
        }
        cid = build_chunk_id(chunk)
        emb = [0.01] * 384
        doc = {**chunk, "chunk_id": cid, "embedding": emb}
        store.upsert_documents([doc])
        assert store.count_documents() == 1
        store.upsert_documents([doc])
        assert store.count_documents() == 1
        hits = store.vector_search(emb, top_k=1, score_threshold=0.0, patient_category="adult")
        assert hits[0]["source_file"] == "t.pdf"
        store.close()