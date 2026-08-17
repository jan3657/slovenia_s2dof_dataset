import random

from data.sidecars.soak_core import pick_range, summarize


def test_pick_range_bounds():
    rng = random.Random(0)
    for _ in range(200):
        a, b = pick_range(rng)
        assert 0 <= a < b
        assert 32_768 <= (b - a + 1) <= 4_194_304


def test_summarize():
    samples = ([{"bytes": 1_000_000, "secs": 1.0, "ok": True}] * 99
               + [{"bytes": 0, "secs": 60.0, "ok": False}])
    s = summarize(samples, wall_secs=50.0)
    assert s["n"] == 100
    assert s["error_rate"] == 0.01
    assert s["p50_secs"] == 1.0
    assert round(s["agg_mb_s"], 2) == round(99.0 / 50.0, 2)


def test_summarize_empty_fails_closed():
    s = summarize([], wall_secs=1.0)
    assert s["n"] == 0
    assert s["error_rate"] == 1.0
    assert s["p50_secs"] == 0.0
    assert s["p95_secs"] == 0.0
    assert s["agg_mb_s"] == 0.0


def test_summarize_all_failures():
    samples = [{"bytes": 0, "secs": 5.0, "ok": False}] * 10
    s = summarize(samples, wall_secs=10.0)
    assert s["error_rate"] == 1.0
    assert s["agg_mb_s"] == 0.0
