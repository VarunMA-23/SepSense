# Patient-Aware Clinical RAG Copilot

SepSense includes an integrated, patient-aware Clinical Decision Support System (CDSS) Copilot built on top of the existing streaming pipeline, local ChromaDB + MiniLM RAG store, optional SepsisAgent GRU World Model, and Gemini reasoning.

## Architecture

```
Kafka / Synthetic / MIMIC Events
  ├── hospital-admissions / patient-vitals / patient-labs / icu-admissions
  ├── sepsis-alerts (XGBoost)
  └── world-model updates (optional GRU World Model)
        │
        ▼
PatientContextEngine (rag/patient_context.py)
  - Per-patient (subject_id) isolated state & context_version
  - Temporal trends (previous, current, delta, sudden change, persistent abnormality)
  - Freshness & outdated/missing parameter tracking (missing != 0)
  - Explicit separation: observed vs derived vs model_prediction vs simulated
        │
        ▼
StreamingCopilotBridge (backend/api/copilot_bridge.py)
  - Batches rapid tick events (debounce)
  - Prioritizes urgent deterioration reassessments
  - Broadcasts updates to /stream/clinical-copilot
        │
        ▼
ClinicalCopilotService (rag/clinical_copilot.py)
  - Patient-aware clinical query construction
  - ChromaDB retrieval (Surviving Sepsis Campaign guidelines)
  - Gemini structured clinical reasoning & patient-isolated Q&A
  - Stale-response protection (context_version check)
```

## API Endpoints

All endpoints are patient-scoped and registered under `/api/patients/{patient_id}`:

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/patients/{patient_id}/copilot/status` | Readiness of context, embeddings, Gemini, and World Model |
| `GET` | `/api/patients/{patient_id}/clinical-context` | Latest `ClinicalStateSnapshot` with vitals, labs, trends, and risk trajectory |
| `POST` | `/api/patients/{patient_id}/clinical-assessment` | Trigger an evidence-grounded `ClinicalAssessment` (`?force=true` to regenerate) |
| `GET` | `/api/patients/{patient_id}/recommendations` | Latest `ClinicalAssessment` and prioritized recommendations |
| `GET` | `/api/patients/{patient_id}/assessments` | Historical `ClinicalAssessment` versions for the patient |
| `POST` | `/api/patients/{patient_id}/copilot/chat` | Patient-aware Q&A (`{"question": "...", "conversation_id": "..."}`) |
| `GET` | `/api/patients/{patient_id}/copilot/chat/history` | Isolated conversation history for the patient |
| `GET` | `/api/patients/{patient_id}/copilot/suggested-questions` | Contextual prompts adapted to the patient's current state |
| `GET` | `/stream/clinical-copilot` | SSE stream of live `copilot-assessment` updates |

## Environment Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `GEMINI_API_KEY` / `SEPSENSE_GEMINI_API_KEY` | — | Required for Gemini clinical reasoning & chat |
| `RAG_GENERATION_MODEL` | `gemini-3.1-flash-lite` | Gemini model for structured assessment & chat |
| `CHROMA_PERSIST_DIRECTORY` | `_data/chroma_db` | Persistent ChromaDB directory |
| `CHROMA_COLLECTION_NAME` | `sepsis_guidelines_minilm` | ChromaDB collection name |
| `COPILOT_REASSESS_INTERVAL_SECONDS` | `15.0` | Minimum interval between routine automatic reassessments |

## Running & Demoing Locally

1. Ingest the Surviving Sepsis Campaign guidelines once:
   ```bash
   python -m rag.ingest_guidelines
   ```
2. Start Kafka, Producer Service, Backend API (`uvicorn backend.api.main:app --port 8000`), and Frontend (`npm run dev` in `frontend/`).
3. Start the **Synthetic Patient Generator** from the dashboard **Data Sources** panel.
4. Click any patient card to open **Patient Monitoring Detail**, then switch to the **Clinical Copilot** tab.
5. Watch the initial context & assessment appear, advance as simulation ticks arrive, click any guideline citation chip to inspect the exact retrieved passage, and ask follow-up questions in the Copilot chat.

## Testing

Run the deterministic unit & integration test suite (uses mocked embeddings, ChromaDB, and Gemini — no paid API calls required):

```bash
pytest tests/rag/test_clinical_copilot.py -v
```

## Clinical Safety & Limitations

- **Decision-support prototype only:** SepSense is not an autonomous treatment system and must not be used to prescribe medications, administer fluids, or initiate vasopressors without qualified clinician judgment.
- **Simulated vs Observed:** World Model trajectories are explicitly labeled as simulated predictions (`is_simulated=True`) and are never mixed into observed vitals or labs.
- **Graceful Degradation:** If Gemini or ChromaDB is unavailable, the Copilot reports an explicit `llm_unavailable` or `insufficient_evidence` state rather than fabricating recommendations or citations.
