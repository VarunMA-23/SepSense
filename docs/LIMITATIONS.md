# Known limitations

## Kafka integration tests

End-to-end tests requiring Redpanda/Docker were **not executed** in CI-less environments where `docker` is unavailable. Unit tests under `tests/adapters/` pass. Follow `docs/LOCAL_DEVELOPMENT.md` to verify on your Mac.

## Single primary adapter

Only one plugin may run at a time. Starting a second plugin returns HTTP 400 until the first is stopped.

## Hospital / EXTERNAL adapters

No production hospital connector is implemented; only a documented extension point (`adapters/docs/PLUGIN_INTERFACE.md`).

## RAG

Unchanged; still requires `_data/rag_config.json` and external services.

## Static demo mode

`VITE_DEMO_MODE=true` still uses embedded `demoData.js` for offline UI preview. It is labelled **Static preview** and is not a substitute for the synthetic Kafka pipeline.

## Producer connect at startup

If Kafka is down at producer service boot, plugins report `connection: error` until Kafka is available and the service is restarted (or connect is retried manually via plugin start after fixing config).

## MIMIC replay without DB

`mimic-replay` requires `_data/mimic_demo.db`. Synthetic generator does not.