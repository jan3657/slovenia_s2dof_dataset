"""Pure helpers for the direct-IPv6 soak (spec §2 transport)."""
from __future__ import annotations

import random
import statistics

MIN_RANGE = 32_768
MAX_RANGE = 4_194_304


def pick_range(rng: random.Random, lo: int = MIN_RANGE,
               hi: int = MAX_RANGE) -> tuple[int, int]:
    size = rng.randint(lo, hi)
    start = rng.randint(0, 8_000_000)
    return start, start + size - 1


def summarize(samples: list[dict], wall_secs: float) -> dict:
    n = len(samples)
    ok = [s for s in samples if s["ok"]]
    lat = sorted(s["secs"] for s in ok) or [0.0]
    # Fail-closed: an empty sample set is not a clean run (error_rate 1.0),
    # not a 0.0 that would pass Task 6's error_rate < 0.01 gate by accident.
    error_rate = 1.0 if n == 0 else (n - len(ok)) / n
    return {"n": n,
            "error_rate": error_rate,
            "p50_secs": statistics.median(lat),
            "p95_secs": lat[min(len(lat) - 1, int(0.95 * len(lat)))],
            "agg_mb_s": sum(s["bytes"] for s in ok) / 1e6 / max(wall_secs, 1e-9),
            "wall_secs": wall_secs}
