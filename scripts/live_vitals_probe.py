#!/usr/bin/env python3
"""2-minute live vitals probe: clock, /api/vitals growth, optional SSE sample."""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import datetime

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
DURATION_S = int(sys.argv[2]) if len(sys.argv) > 2 else 120
PATIENT = sys.argv[3] if len(sys.argv) > 3 else None


def get(path: str) -> dict | list:
    with urllib.request.urlopen(f"{API}{path}", timeout=10) as r:
        return json.loads(r.read().decode())


def try_get(path: str) -> dict | list | None:
    try:
        return get(path)
    except Exception:
        return None


def count_points_for_patient(vitals: list, patient_id: str) -> tuple[int, str | None]:
    n = 0
    latest = None
    for row in vitals:
        sid = str((row.get("patient") or {}).get("subject_id", ""))
        if PATIENT and sid != str(PATIENT):
            continue
        n += 1
        t = row.get("event_time")
        if t and (latest is None or t > latest):
            latest = t
    return n, latest


def main() -> int:
    health0 = get("/health")
    vitals0 = get("/api/vitals")
    clock0 = try_get("/clock/status") or {}
    ce0 = health0.get("recent_chartevents", 0)
    pts0, latest0 = count_points_for_patient(vitals0, PATIENT or "")

    print(f"=== live vitals probe ({DURATION_S}s) ===")
    print(f"t0 clock={clock0.get('current_time')} running={clock0.get('is_running')}")
    print(f"t0 health chartevents={ce0} api_vitals_rows={len(vitals0)} filter_pts={pts0} latest={latest0}")

    t_end = time.time() + DURATION_S
    samples = []
    while time.time() < t_end:
        time.sleep(5)
        health = get("/health")
        vitals = get("/api/vitals")
        clock = try_get("/clock/status") or {}
        ce = health.get("recent_chartevents", 0)
        pts, latest = count_points_for_patient(vitals, PATIENT or "")
        samples.append((ce, len(vitals), pts, latest, clock.get("current_time")))
        print(
            f"  tick ce={ce} vitals={len(vitals)} pts={pts} latest={latest} clock={clock.get('current_time')}"
        )

    health1 = get("/health")
    vitals1 = get("/api/vitals")
    clock1 = try_get("/clock/status") or {}
    ce1 = health1.get("recent_chartevents", 0)
    pts1, latest1 = count_points_for_patient(vitals1, PATIENT or "")

    print("=== summary ===")
    print(f"chartevents {ce0} -> {ce1} (delta {ce1 - ce0})")
    print(f"patient points {pts0} -> {pts1} (delta {pts1 - pts0})")
    print(f"latest time {latest0} -> {latest1}")
    print(f"clock {clock0.get('current_time')} -> {clock1.get('current_time')}")

    ok = ce1 > ce0 and (pts1 > pts0 or ce1 - ce0 >= 20)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())