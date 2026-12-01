# Adapter architecture

Sepsense ingests clinical-style events through **data source adapters** managed by `AdapterManager` in the producer service (port **9001**).

## Data flow

```
Adapter (synthetic | mimic-replay) → KafkaEventPublisher → Kafka topics
→ UnifiedConsumer (backend :8000) → ML / RAG → SSE → React dashboard
```

Only **one primary adapter** may run at a time.

## Built-in plugins

| plugin_id | data_class | Description |
|-----------|------------|-------------|
| `mimic-replay` | REPLAY | SQLite window replay from `_data/mimic_demo.db` |
| `synthetic-generator` | SYNTHETIC | Continuous simulated patients (not real PHI) |

## Provenance

Every adapter-published event includes:

```json
"provenance": {
  "plugin_id": "synthetic-generator",
  "plugin_version": "1.0.0",
  "data_class": "SYNTHETIC",
  "simulation_time": "2110-01-01 00:00:00",
  "published_at": "2026-12-01T12:00:00Z"
}
```

Synthetic events may also include `clinical_context` for ML without MIMIC SQLite lookups.

## Legacy compatibility

- `POST /start` / `POST /stop` on the producer service still start **mimic-replay**.
- Backend `/api/simulation/*` proxies unchanged.