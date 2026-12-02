"""
Timing benchmark for noting the sources of each stored batch (runs on the event loop for every
batch): with no app watched by a quiet-source rule, and with two.

    .venv/bin/pytest backend/tests/test_source_activity_benchmark.py -m benchmark -s
"""

import time

import pytest

from app.services.source_activity import SourceActivity

pytestmark = pytest.mark.benchmark

BATCH_SIZE = 1_000
ROUNDS = 2_000


def _batch() -> list[dict]:
    return [
        {"source_ip": f"192.168.1.{i % 40}", "source_kind": 1 + i % 2, "app_name": f"app-{i % 25}"}
        for i in range(BATCH_SIZE)
    ]


def _time(activity: SourceActivity, batch: list[dict]) -> float:
    activity.note(batch, now_us=1)
    started = time.perf_counter()
    for n in range(ROUNDS):
        activity.note(batch, now_us=n + 2)
    return (time.perf_counter() - started) / ROUNDS * 1e6


def test_note_cost_per_batch():
    batch = _batch()
    plain = _time(SourceActivity(), batch)
    lines = [f"\nSourceActivity.note, batches of {BATCH_SIZE:,}:", f"  no watched apps: {plain:.1f} us per batch"]
    watching = SourceActivity()
    if hasattr(watching, "set_watched"):
        watching.set_watched({"app-3", "plex"}, set())
        lines.append(f"  two watched apps: {_time(watching, batch):.1f} us per batch")
    print("\n".join(lines))
