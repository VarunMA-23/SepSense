# Sepsense


Sepsense is a lightweight real-time sepsis monitoring prototype. It replays MIMIC-IV style clinical events, scores sepsis risk as data arrives, and presents an interactive patient timeline in React.

This is a local prototype intended for a very small group of users. It has no Docker or cloud deployment configuration beyond optional local Redpanda for Kafka.

## What it does

- **Streaming pipeline:** Admissions, labs, ICU stays and vitals are replayed from SQLite or synthetic adapters into Kafka topics.
- **Real-time inference:** An XGBoost classifier uses 23 clinical features, with IterativeImputer for missing values and SOFA-based features.
- **Clinical World Model (optional):** Pretrained SepsisAgent GRU for trajectory simulation when checkpoints are present.
- **Clinical recommendations:** Optional RAG over Surviving Sepsis Campaign PDFs using local ChromaDB + Gemini (see `docs/RAG_LOCAL.md`).
- **Live dashboard:** FastAPI Server-Sent Events feed a React dashboard with live monitoring, risk history, labs, vitals and simulation controls.

## Data source adapters

Plugins publish to the same Kafka topics as before. See `adapters/docs/ARCHITECTURE.md`, `adapters/docs/PLUGIN_INTERFACE.md`, and `docs/LOCAL_DEVELOPMENT.md` (local Redpanda + PLAINTEXT). The dashboard **Data sources** panel controls **Synthetic** and **MIMIC replay** when `VITE_DEMO_MODE=false`.

## Architecture

| Directory | Purpose |
| --- | --- |
| `adapters/` | AdapterManager, Kafka publisher, synthetic + MIMIC replay plugins |
| `producer_service/` | FastAPI service on port 9001 that owns the simulation clock and producer thread |
| `backend/` | FastAPI service on port 8000 that consumes Kafka and exposes REST + SSE endpoints |
| `coordinator/` | Simulation clock used by the producer |
| `producers/` | SQLite-to-Kafka event producers |
| `ml/` | Feature engineering, training scripts, streaming inference, World Model |
| `rag/` | PDF ingestion, embeddings and recommendation generation |
| `frontend/` | React + Vite dashboard |
| `_data/` | Local database and credentials (not committed) |

## Prerequisites

- **Python 3.11+**
- **Node.js 18+** and npm
- **uv** (Python package manager)
- **Docker** for local [Redpanda](https://redpanda.com/) on `127.0.0.1:9092`, or a remote Kafka cluster (Confluent Cloud with SASL)
- **MIMIC-IV demo SQLite DB** (`mimic_demo.db`) — optional if you only use **Synthetic**
- Optional: **Gemini API key** for RAG (local ChromaDB at `_data/chroma_db/`)
- Optional: SepsisAgent World Model checkpoints — see `docs/WORLD_MODEL_ARCHITECTURE.md`

## Setup

### 1. Install Python dependencies

From the repository root:

```bash
uv sync
```

Activate the virtual environment:

```bash
# macOS/Linux
source .venv/bin/activate

# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

### 2. Add local data/config files

Create/populate `_data/` (gitignored):

```text
_data/
  mimic_demo.db       # Optional: required for MIMIC replay
  kafka_config.json   # Required: Kafka connection (see local Redpanda below)
  rag_config.json     # Optional: enables RAG recommendations
```

For **Confluent Cloud**, `_data/kafka_config.json` uses SASL_SSL:

```json
{
  "bootstrap_servers": "host:port",
  "sasl_username": "...",
  "sasl_password": "...",
  "sasl_mechanism": "PLAIN",
  "security_protocol": "SASL_SSL"
}
```

RAG (optional): set `GEMINI_API_KEY` in `.env.local` or copy `config/rag_config.example.json` → `_data/rag_config.json`. See `docs/RAG_LOCAL.md`.

Environment variables override config files with the `SEPSENSE_` prefix (e.g., `SEPSENSE_KAFKA_BOOTSTRAP_SERVERS`, `SEPSENSE_GEMINI_API_KEY`).

### 3. Prepare ML artifacts (if missing)

```bash
python -m ml.training.train_local
```

Writes `sepsis_model.pkl`, `imputer.pkl`, `label_encoder.pkl`, and `feature_names.json` to `ml/models/local/` (gitignored).

### 4. Ingest RAG guidelines (optional)

```bash
python -m rag.ingest_guidelines
```

## Complete local stack (Redpanda + continuous pipeline)

End-to-end flow:

```text
Redpanda (:9092)  →  Producer (:9001)  →  Kafka topics  →  Backend (:8000)  →  SSE  →  Frontend (:5173)
                              ↑                                    ↓
                        simulation clock              XGBoost + optional World Model
```

Keep **four processes** running (each in its own terminal) for a live, continuous stream:

| # | Service | Port | Role |
| --- | --- | --- | --- |
| 1 | Redpanda (Docker) | 9092 | Message bus |
| 2 | Producer service | 9001 | Adapters publish events to Kafka |
| 3 | Backend API | 8000 | Consumes Kafka, ML inference, REST + SSE |
| 4 | Frontend (Vite) | 5173 | Dashboard |

### 1. Start Redpanda

```bash
docker compose -f docker-compose.kafka.yml up -d
```

Create Kafka topics (once):

```bash
docker compose -f docker-compose.kafka.yml exec redpanda \
  rpk topic create hospital-admissions patient-labs icu-admissions patient-vitals sepsis-alerts clinical-recommendations
```

Verify:

```bash
docker compose -f docker-compose.kafka.yml exec redpanda rpk cluster health
```

Stop when finished: `docker compose -f docker-compose.kafka.yml down`.

### 2. Point the app at local Kafka

```bash
cp config/kafka_config.local.PLAINTEXT.example.json _data/kafka_config.json
```

Uses `127.0.0.1:9092` and `PLAINTEXT` (no SASL).

### 3. Run producer, backend, and frontend

```bash
source .venv/bin/activate

# Terminal A — producer
uvicorn producer_service.main:app --host 127.0.0.1 --port 9001

# Terminal B — backend (avoid --reload on macOS with XGBoost + PyTorch)
./scripts/run-backend.sh

# Terminal C — frontend
cd frontend && npm install && npm run dev
```

Health checks:

```bash
curl http://localhost:9001/health
curl http://localhost:8000/health
```

Open [http://localhost:5173](http://localhost:5173).

### 4. Start continuous data (synthetic)

**Data sources → Synthetic Patient Generator → Start**, or:

```bash
curl -X POST http://localhost:9001/api/plugins/synthetic-generator/start \
  -H "Content-Type: application/json" \
  -d '{"start_time":"2110-01-01 00:00:00","tick_minutes":15,"tick_interval":2,"config":{"patient_count":3}}'
```

Stop:

```bash
curl -X POST http://localhost:9001/api/plugins/synthetic-generator/stop
```

### 5. MIMIC replay (optional)

Requires `_data/mimic_demo.db`. Start from UI or:

```bash
curl -X POST http://localhost:9001/api/plugins/mimic-replay/start \
  -H "Content-Type: application/json" \
  -d '{"start_time":"2110-01-01 00:00:00","tick_minutes":15,"tick_interval":2,"config":{"subject_ids":[10000032,10000980]}}'
```

Only one primary adapter should run at a time.

### 6. World Model (optional)

Copy SepsisAgent checkpoints into `SepsisAgent-main/worldmodel/` or set:

```bash
export SEPSENSE_WORLDMODEL_DIR="/path/to/worldmodel"
```

Restart the backend. Without weights, XGBoost streaming still works; GRU simulation is unavailable.

More detail: `docs/LOCAL_DEVELOPMENT.md`, `docs/WORLD_MODEL_ARCHITECTURE.md`.

## Frontend configuration

Create `frontend/.env` (gitignored):

```env
VITE_API_URL=http://localhost:8000
VITE_DEMO_MODE=false
```

Set `VITE_DEMO_MODE=true` for offline UI preview only (no Kafka). Restart Vite after changes.

## Useful endpoints

| Service | Endpoint | Purpose |
| --- | --- | --- |
| Backend | `GET /health` | Backend/consumer status |
| Backend | `GET /api/data-sources` | List adapter plugins (proxied) |
| Backend | `GET /api/patients/{id}/world-model/status` | World Model availability |
| Backend | `GET /stream/*` | SSE streams for dashboard |
| Producer | `GET /api/plugins` | Registered adapters |
| Producer | `POST /api/plugins/{id}/start` | Start adapter stream |

## Troubleshooting

- **Kafka config not found:** ensure `_data/kafka_config.json` exists or set `SEPSENSE_KAFKA_*` env vars.
- **Data sources empty / producer offline message:** the UI calls the **backend** on port **8000**; start `./scripts/run-backend.sh` and leave the terminal open.
- **Backend crashes on startup (macOS):** do not use `--reload`; XGBoost must load before PyTorch (`backend/api/ml_native_init.py`).
- **No live data in UI:** `VITE_DEMO_MODE=false`, backend + producer + Redpanda running; start an adapter from **Data sources**.
- **Missing model artifacts:** run `python -m ml.training.train_local`.
- **World Model unavailable:** add checkpoint files or `SEPSENSE_WORLDMODEL_DIR`.
- **RAG disabled:** set `GEMINI_API_KEY`, run `python -m rag.ingest_guidelines`, see `docs/RAG_LOCAL.md`.

## Frontend notes

React + Vite, D3 charts, plain CSS, light/dark themes.

## Model details

The classifier uses 23 features with `LOW` / `MEDIUM` / `HIGH` / `CRITICAL` alert levels. Predictions are throttled to reduce alert fatigue.

<!-- WHACKIEST-AUTO:BEGIN -->
## Project snapshot (wHACKiest auto-generated)

_Last updated: 2026-12-01 14:23 UTC. Manual sections above/below this block are preserved._

### Problem context

**Category:** AI/ML + real-time web application (healthcare monitoring prototype)

Sepsense streams hospital-style clinical events (MIMIC replay or synthetic adapters) through Kafka,
scores sepsis risk in near real time, and surfaces vitals, labs, alerts, optional RAG recommendations,
and an optional Clinical World Model for counterfactual trajectory simulation. The goal is a credible
local demo of streaming ML + live clinical dashboards without claiming production clinical readiness.

### Classification

**AI/ML** | **Real-time web application** | **Clinical decision support (RAG)**

### Technology stack

- Python 3.11+ (FastAPI, uvicorn)
- React + Vite
- D3.js charts
- Redpanda/Kafka (local or Confluent)
- XGBoost streaming classifier
- SepsisAgent GRU World Model (optional)
- RAG: ChromaDB + local embeddings + Gemini

### Key capabilities

- Synthetic + MIMIC replay data-source adapters
- Unified Kafka consumer with SSE vitals/labs/alerts
- Live monitoring dashboard with per-patient vitals
- World Model counterfactual simulation UI
- Local stack scripts (`run-all.sh` / `stop-all.sh`)

### AI/ML notes

- 23-feature XGBoost model with SOFA-style signals and alert throttling
- Optional GRU world model for simulated trajectories (not blended into live vitals)
- Synthetic vs replay provenance exposed in the UI

### Security & data

- Do not commit `_data/`, `.env`, API keys, or MIMIC credentials
- Prototype only — not validated for clinical deployment

### Commit convention (wHACKiest)

Use `<prefix>: <description>` — e.g. `brainwave: extend world model worker`, `unbreak: fix vitals SSE backlog`, `scribble: update setup guide`.

Install hooks: `pip install pre-commit && pre-commit install -t pre-commit -t prepare-commit-msg -t commit-msg`

<!-- WHACKIEST-AUTO:END -->
## Data notice

MIMIC-IV data requires credentialed access. Keep `_data/` private and never commit database files, credentials or API keys.
