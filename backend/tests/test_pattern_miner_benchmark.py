"""
Benchmark of the pattern miner's hot path: ``DrainMiner.match_or_create`` on lines that match an
existing pattern of their own length, for eight apps with 150 patterns each. A second run adds 20
variable (one ``<**>``) templates per app: since every line here matches fully in the length
tree, ``best_match`` skips them, so this shows that exact matches pay nothing for them, not the
cost of lines near a variable template (measure that on real data). Excluded from the
default run; run it with:

    .venv/bin/pytest backend/tests/test_pattern_miner_benchmark.py -m benchmark -s

It prints lines per second, so figures from before and after a change can be compared on the
same machine.
"""

import random
import time

import pytest

from app.core.pattern_miner import DrainMiner

pytestmark = pytest.mark.benchmark

APPS = ["nginx", "sshd", "kernel", "dockerd", "postgres", "valkey", "radarr", "plex"]
PATTERNS_PER_APP = 150
VARIABLE_PER_APP = 20
LINE_COUNT = 40000
VERBS = ["Accepted", "Rejected", "Started", "Stopped", "Opened", "Closed", "Queued", "Finished", "Skipped", "Retried"]
NOUNS = ["connection", "session", "job", "task", "stream", "socket", "lease", "volume", "mount", "worker"]
TAILS = ["from", "for", "on", "with", "after", "via", "into", "near", "under", "over"]


def _shape(i: int) -> str:
    """One of 1,000 line shapes: three words picked by i, then numbers that vary per line."""
    v, n, t = VERBS[i % 10], NOUNS[(i // 10) % 10], TAILS[(i // 100) % 10]
    extra = " ".join(f"k{j}={{n}}" for j in range(i % 4))
    return f"{v} {n} {t} host-{{n}} port {{n}} {extra} took {{n}}ms".replace("  ", " ")


def _build(with_variable: bool) -> tuple[DrainMiner, list[tuple[str, str]]]:
    rng = random.Random(7)
    miner = DrainMiner()
    shapes: dict[str, list[str]] = {}
    pid = 0
    for app in APPS:
        picked = rng.sample(range(1000), PATTERNS_PER_APP)
        shapes[app] = [_shape(i) for i in picked]
        for s in shapes[app]:
            miner.match_or_create(app, s.format(n=1))
        if with_variable:
            for k in range(VARIABLE_PER_APP):
                pid += 1
                miner.load_existing(
                    100000 + pid, app, f"[Info] Service{k}: Report for <**> sent to client from indexer <*>", False
                )
    lines = []
    for _ in range(LINE_COUNT):
        app = rng.choice(APPS)
        lines.append((app, rng.choice(shapes[app]).format(n=rng.randint(2, 99999))))
    return miner, lines


@pytest.mark.parametrize("with_variable", [False, True], ids=["fixed-only", "with-variable"])
def test_match_or_create_throughput(with_variable):
    miner, lines = _build(with_variable)
    before = len(miner.by_id)
    start = time.perf_counter()
    for app, line in lines:
        miner.match_or_create(app, line)
    elapsed = time.perf_counter() - start
    assert len(miner.by_id) == before
    print(f"\nmatch_or_create ({'with' if with_variable else 'no'} variable templates): "
          f"{LINE_COUNT / elapsed:,.0f} lines/s ({elapsed:.2f} s for {LINE_COUNT})")
