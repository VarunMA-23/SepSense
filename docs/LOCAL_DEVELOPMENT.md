# Local development on macOS (adapters + Kafka)

## 1. Dependencies

```bash
uv sync --extra dev
source .venv/bin/activate
cd frontend && npm install
```

## 2. Local Kafka (Redpanda)

```bash
docker compose -f docker-compose.kafka.yml up -d
```

Create topics (once):

```bash
docker compose -f docker-compose.kafka.yml exec redpanda \
  rpk topic create hospital-admissions patient-labs icu-admissions patient-vitals sepsis-alerts clinical-recommendations
```

## 3. Kafka config (no secrets)

```bash
cp config/kafka_config.local.PLAINTEXT.example.json _data/kafka_config.json
```

## 4. Data and model

- Place `_data/mimic_demo.db` for MIMIC replay (optional for synthetic-only).
- Train model if needed: `python -m ml.training.train_local`

## 5. Run services

```bash
# Terminal 1
./scripts/run-backend.sh

# Terminal 2
uvicorn producer_service.main:app --host 127.0.0.1 --port 9001

# Terminal 3
cd frontend
# VITE_DEMO_MODE=false in .env
npm run dev
```

## 6. Start synthetic stream

Use the **Data sources** panel → **Synthetic Patient Generator** → Start, or:

```bash
curl -X POST http://localhost:9001/api/plugins/synthetic-generator/start \
  -H "Content-Type: application/json" \
  -d '{"start_time":"2110-01-01 00:00:00","tick_minutes":15,"tick_interval":2,"config":{"patient_count":3}}'
```

Events are labelled **SYNTHETIC** in the UI via `provenance.data_class`.