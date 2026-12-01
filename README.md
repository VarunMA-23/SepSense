# Sepsense

Sepsense is a lightweight real-time sepsis monitoring prototype. It replays MIMIC-IV style clinical events, scores sepsis risk as data arrives, and presents an interactive patient timeline in React.

This is a local prototype intended for a very small group of users. It has no Docker or cloud deployment configuration.

## What it does

- **Streaming pipeline:** Admissions, labs, ICU stays and vitals are replayed from SQLite into Kafka topics.
- **Real-time inference:** An XGBoost classifier uses 23 clinical features, with IterativeImputer for missing values and SOFA-based features.
- **Clinical recommendations:** Optional RAG over Surviving Sepsis Campaign PDFs using MongoDB Atlas and Gemini.
- **Live dashboard:** FastAPI Server-Sent Events feed a React dashboard with timeline, risk history, labs, vitals and simulation controls.

## Architecture

| Directory | Purpose |
| --- | --- |
| `producer_service/` | FastAPI service on port 9001 that owns the simulation clock and producer thread |
| `backend/` | FastAPI service on port 8000 that consumes Kafka and exposes REST + SSE endpoints |
| `coordinator/` | Simulation clock used by the producer |
| `producers/` | SQLite-to-Kafka event producers |
| `ml/` | Feature engineering, training scripts and streaming inference module |
| `rag/` | PDF ingestion, embeddings and recommendation generation |
| `frontend/` | React + Vite dashboard |
| `_data/` | Local database and credentials (not committed) |

## Prerequisites

- **Python 3.11+**
- **Node.js 18+** and npm
- **uv** (Python package manager)
- **Kafka cluster** credentials (e.g., Confluent Cloud)
- **MIMIC-IV demo SQLite DB** (`mimic_demo.db`)
- Optional for RAG recommendations: **MongoDB Atlas** + **Gemini API key**

## Setup

### 1. Install Python dependencies

From the repository root:

```bash
uv sync
```

Activate the virtual environment:

```bash
# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# macOS/Linux
source .venv/bin/activate
```

### 2. Add local data/config files

Create/populate `_data/` (gitignored):

```text
_data/
  mimic_demo.db       # Required: MIMIC-IV demo SQLite database
  kafka_config.json   # Required: Kafka credentials
  rag_config.json     # Optional: enables RAG recommendations
```

`_data/kafka_config.json`:

```json
{
  "bootstrap_servers": "host:port",
  "sasl_username": "...",
  "sasl_password": "...",
  "sasl_mechanism": "PLAIN",
  "security_protocol": "SASL_SSL"
}
```

`_data/rag_config.json` (optional):

```json
{
  "mongodb_connection_string": "cluster0.xxxxx.mongodb.net",
  "mongodb_username": "...",
  "mongodb_password": "...",
  "mongodb_database": "sepsis_guidelines",
  "mongodb_collection": "guideline_chunks",
  "gemini_api_key": "...",
  "rag_enabled": true,
  "rag_probability_threshold": 0.5
}
```

Environment variables override config files with the `SEPSENSE_` prefix (e.g., `SEPSENSE_KAFKA_BOOTSTRAP_SERVERS`, `SEPSENSE_GEMINI_API_KEY`).

### 3. Prepare ML artifacts (if missing)

Train the local model:

```bash
python -m ml.training.train_local
```

This writes `sepsis_model.pkl`, `imputer.pkl`, `label_encoder.pkl`, and `feature_names.json` to `ml/models/local/`.

### 4. Ingest RAG guidelines (optional)

If `rag_config.json` is configured:

```bash
python -m rag.ingest_guidelines
```

## Run the application

Run the services in **separate terminals** from the repository root (with the Python env activated).

### 1. Start backend API (consumer + SSE)

```bash
uvicorn backend.api.main:app --reload --port 8000
```

- API: `http://localhost:8000`
- Health check: `http://localhost:8000/health`

### 2. Start producer service (simulation clock + Kafka producer)

```bash
uvicorn producer_service.main:app --reload --port 9001
```

- Producer service: `http://localhost:9001`
- Health check: `http://localhost:9001/health`

### 3. Start frontend dashboard

```bash
cd frontend
npm install
npm run dev
```

- Frontend: `http://localhost:5173`

## Frontend configuration

Create `frontend/.env` as needed:

```env
# Backend API URL (default: http://localhost:8000)
VITE_API_URL=http://localhost:8000

# true = preloaded demo data, false = live backend stream
VITE_DEMO_MODE=false
```

Restart Vite after changing `.env`.

## Run a simulation

Use the dashboard **Controls** panel, or start via API:

```bash
curl -X POST http://localhost:9001/start \
  -H "Content-Type: application/json" \
  -d '{
    "subject_ids": [10000032, 10000980],
    "start_time": "2110-01-01 00:00:00",
    "tick_minutes": 15,
    "tick_interval": 2
  }'
```

Stop simulation:

```bash
curl -X POST http://localhost:9001/stop
```

## Useful endpoints

| Service | Endpoint | Purpose |
| --- | --- | --- |
| Backend | `GET /health` | Backend/consumer status |
| Backend | `GET /api/simulation/status` | Simulation status (proxied) |
| Backend | `GET /stream/*` | SSE streams for dashboard |
| Producer | `GET /status` | Producer status |
| Producer | `POST /start` | Start simulation |
| Producer | `POST /stop` | Stop simulation |

## Troubleshooting

- **Kafka config not found**: ensure `_data/kafka_config.json` exists, or set `SEPSENSE_KAFKA_*` env vars.
- **Producer service unavailable**: start producer on port `9001` before starting simulation from backend/dashboard.
- **No live data in UI**: set `VITE_DEMO_MODE=false`, confirm backend/producer are running, and check browser console/network.
- **Missing model artifacts**: run `python -m ml.training.train_local`.
- **RAG disabled/unavailable**: verify `_data/rag_config.json` or `SEPSENSE_RAG_*`/MongoDB/Gemini settings.

## Frontend notes

The UI is built with React and Vite. D3 powers the timeline and charts. Styling is plain CSS with tokens, no UI framework, and no external font downloads. It supports light and dark themes via a local toggle.

## Model details

The classifier uses 23 features: demographics, comorbidities, vital signs, selected labs, SOFA score components and mechanical ventilation. Alerts are grouped into `LOW`, `MEDIUM`, `HIGH` and `CRITICAL` risk levels. Predictions are throttled to reduce alert fatigue, with exceptions for critical events.

## Data notice

MIMIC-IV data requires credentialed access. Keep `_data/` private and never commit database files, credentials or API keys.
