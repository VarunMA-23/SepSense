from ml.streaming.throttler import PredictionThrottler


def test_critical_events_only_once_per_tick():
    t = PredictionThrottler(tick_interval=3)
    hadm = "99000001"
    event_time = "2110-01-01 01:00:00"
    assert t.should_predict(hadm, event_time, tick_duration_minutes=15, is_critical_event=True)
    assert not t.should_predict(hadm, event_time, tick_duration_minutes=15, is_critical_event=True)
    assert not t.should_predict(hadm, event_time, tick_duration_minutes=15, is_critical_event=True)
    assert t.should_predict(
        hadm, "2110-01-01 01:15:00", tick_duration_minutes=15, is_critical_event=True
    )