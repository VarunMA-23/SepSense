"""Synthetic generator consistency (no Kafka)."""

from datetime import datetime, timedelta

from adapters.plugins.synthetic_generator import (
    SyntheticGeneratorAdapter,
    synthetic_labevent_id,
)
from adapters.status import RuntimeState


class _NoKafkaPublisher:
    def __init__(self):
        self.events = []

    def publish(self, event, **kwargs):
        self.events.append(event)
        return "topic"

    def flush(self, timeout=5):
        pass

    def reset_stats(self):
        pass


def _lab_ids(events):
    return [
        e["lab"]["labevent_id"]
        for e in events
        if e.get("event_type") == "LAB_RESULT"
    ]


def test_synthetic_patient_ids_stable_across_ticks():
    gen = SyntheticGeneratorAdapter()

    gen._publisher = _NoKafkaPublisher()  # noqa: SLF001
    gen._runtime = RuntimeState.RUNNING
    gen.start({"patient_count": 2, "seed": 7, "run_id": "test-run-stable"})

    gen.process_tick("2110-01-01 00:00:00", "2110-01-01 00:15:00", "2110-01-01 00:00:00")
    gen.process_tick("2110-01-01 00:15:00", "2110-01-01 00:30:00", "2110-01-01 00:15:00")

    subjects = {e["patient"]["subject_id"] for e in gen._publisher.events}
    assert subjects == {"90000001", "90000002"}

    hadms = {e.get("admission", {}).get("hadm_id") for e in gen._publisher.events if e.get("admission")}
    assert "99000001" in hadms and "99000002" in hadms

    for e in gen._publisher.events:
        assert "clinical_context" in e
        assert "comorbidities" in e["clinical_context"]


def test_synthetic_labevent_ids_unique_across_patients():
    gen = SyntheticGeneratorAdapter()

    gen._publisher = _NoKafkaPublisher()  # noqa: SLF001
    gen._runtime = RuntimeState.RUNNING
    gen.start({"patient_count": 3, "seed": 1, "run_id": "test-run-across-patients"})
    gen.process_tick("2110-01-01 00:00:00", "2110-01-01 00:15:00", "2110-01-01 00:00:00")

    lab_ids = _lab_ids(gen._publisher.events)
    assert len(lab_ids) == len(set(lab_ids))


def test_synthetic_labevent_id_deterministic_for_run():
    a = synthetic_labevent_id("synthetic-generator", "run-a", 90_000_001, 12, 3)
    b = synthetic_labevent_id("synthetic-generator", "run-a", 90_000_001, 12, 3)
    c = synthetic_labevent_id("synthetic-generator", "run-b", 90_000_001, 12, 3)
    assert a == b
    assert a == "synthetic-generator:run-a:90000001:t12:o3"
    assert c != a


def test_legacy_numeric_formula_would_collide_across_patients():
    """Documents why subject_id * 1000 + event_seq * 10 + offset was replaced."""

    def legacy_id(subject_id: int, event_seq: int, offset: int) -> int:
        return subject_id * 1_000 + event_seq * 10 + offset

    # Adjacent synthetic subjects differ by 1000 in the legacy base; panel slots are
    # spaced by 10 per tick, so cross-patient collision occurs near event_seq 100.
    p0 = legacy_id(90_000_001, 100, 1)
    p1 = legacy_id(90_000_002, 0, 1)
    assert p0 == p1


def test_synthetic_labevent_ids_long_running_simulation():
    gen = SyntheticGeneratorAdapter()
    gen._publisher = _NoKafkaPublisher()  # noqa: SLF001
    gen._runtime = RuntimeState.RUNNING
    gen.start({"patient_count": 3, "seed": 99, "run_id": "long-run"})

    base = datetime(2110, 1, 1)
    tick_count = 1_500
    for i in range(tick_count):
        sim = (base + timedelta(minutes=15 * i)).strftime("%Y-%m-%d %H:%M:%S")
        gen.process_tick(sim, sim, sim)

    lab_ids = _lab_ids(gen._publisher.events)
    expected = 3 * tick_count * 4
    assert len(lab_ids) == expected
    assert len(set(lab_ids)) == expected


def test_synthetic_labevent_ids_unique_across_generator_runs():
    runs = []
    for run_idx in range(3):
        gen = SyntheticGeneratorAdapter()
        gen._publisher = _NoKafkaPublisher()  # noqa: SLF001
        gen._runtime = RuntimeState.RUNNING
        gen.start(
            {
                "patient_count": 2,
                "seed": 42,
                "run_id": f"dataset-repeat-{run_idx}",
            }
        )
        for i in range(50):
            sim = f"2110-01-01 {i // 4:02d}:{(i % 4) * 15:02d}:00"
            gen.process_tick(sim, sim, sim)
        runs.append(set(_lab_ids(gen._publisher.events)))

    assert runs[0] & runs[1] == set()
    assert runs[1] & runs[2] == set()
    assert len(runs[0]) == 2 * 50 * 4