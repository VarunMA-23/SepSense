# Local RAG (ChromaDB + Gemini)

```
PDFs → pdfplumber → chunking → local MiniLM embeddings (384-d)
  → ChromaDB (_data/chroma_db/) → retrieval → Gemini 2.0 Flash LLM
  → Kafka clinical-recommendations → Backend SSE → React
```

## Configuration

Only **Gemini** is required (no MongoDB).

```bash
cp config/env.local.example .env.local
# Set GEMINI_API_KEY=…
```

Optional `_data/rag_config.json` from `config/rag_config.example.json`.

| Setting | Default |
|---------|---------|
| `chroma_persist_directory` | `_data/chroma_db` |
| `chroma_collection_name` | `sepsis_guidelines_minilm` |
| `embedding_provider` | `local` |
| `embedding_model` | `sentence-transformers/all-MiniLM-L6-v2` (384-d) |
| `generation_model` | `gemini-3.1-flash-lite` (free tier; alternates: `gemini-3.5-flash-lite`, `gemini-flash-lite-latest`) |
| `retrieval_score_threshold` | `0.7` |
| `rag_probability_threshold` | `0.5` (alerts at/above this trigger RAG) |

## Ingest

```bash
source .venv/bin/activate
python -m rag.ingest_guidelines
```

Idempotent: upserts by deterministic `chunk_id`. Re-running does not duplicate chunks.

**Destructive reset only:**

```bash
python -m rag.ingest_guidelines --clear
```

## Verify

```bash
python -m rag.verify_pipeline
python -m rag.verify_pipeline --generate
```

## Live pipeline

1. Ingest guidelines once.
2. Start backend with `GEMINI_API_KEY` set (`./scripts/run-backend.sh`).
3. Stream synthetic patients; sepsis alerts ≥ threshold trigger RAG.
4. Recommendations appear on `/stream/clinical-recommendations` and patient detail UI.

## Troubleshooting

| Issue | Action |
|-------|--------|
| `rag_module_enabled: false` | Set `GEMINI_API_KEY` (generation), run ingest, enable `rag_enabled` |
| Empty retrieval | Run ingest; check `_data/chroma_db` exists |
| Embedding model mismatch | Do not mix vectors; use `--clear` and re-ingest |
| No recommendations | Alert probability must be ≥ `rag_probability_threshold` |

Data under `_data/chroma_db/` is gitignored via `_data/*`.