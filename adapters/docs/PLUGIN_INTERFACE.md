# Plugin interface for third-party adapters

## Contract

Implement `adapters.base.BaseDataSourceAdapter`:

| Method | Description |
|--------|-------------|
| `connect()` | Open Kafka publisher and other resources |
| `disconnect()` | Release resources |
| `start(config)` | Begin streaming (manager runs `process_tick` in a thread) |
| `stop()` | Stop streaming |
| `get_status()` | Return `AdapterStatus` |
| `process_tick(window_start, window_end, simulation_time)` | Emit events for the current simulation window |

Optional: `pause()`, `resume()`, `reset()`, `configure()`.

## Registration

```python
from adapters.registry import register_adapter

register_adapter("my-hospital", MyHospitalAdapter)
```

## Event rules

1. Use existing `event_type` values: `ADMISSION`, `LAB_RESULT`, `ICU_ADMISSION`, `CHARTEVENT`.
2. Call `validate_canonical_event` before publish (handled by `KafkaEventPublisher`).
3. Set `data_class` to `LIVE` or `EXTERNAL` for real integrations.
4. Never omit provenance (publisher attaches it automatically).

## Kafka topics

Mapped in `adapters/schema.py` — do not invent new topics without updating `UnifiedConsumer`.