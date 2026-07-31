"""Ordering and determinism for the shared process-pool map.

`candidates.parquet` is compared byte-for-byte against the serial build, so the
only property that matters here is that parallel output equals serial output
element for element, whatever order the workers happen to finish in.
"""
import time

from data.aerial.corpus.parallel import default_workers, ordered_map


def _slow_square(n: int) -> int:
    # Descending sleep: without index-keyed collection the first item finishes
    # LAST, so any completion-ordered implementation fails this test.
    time.sleep((20 - n) * 0.005)
    return n * n


def _identity(x):
    return x


def test_parallel_output_is_in_input_order_not_completion_order():
    items = list(range(20))
    assert ordered_map(_slow_square, items, workers=4) == tuple(n * n for n in items)


def test_parallel_result_equals_serial_result():
    items = list(range(20))
    assert ordered_map(_slow_square, items, workers=4) == ordered_map(
        _slow_square, items, workers=1)


def test_one_worker_runs_inline_and_still_returns_a_tuple():
    assert ordered_map(_identity, [1, 2, 3], workers=1) == (1, 2, 3)


def test_empty_input_is_allowed():
    assert ordered_map(_identity, [], workers=4) == ()


def test_default_workers_leaves_headroom_and_is_at_least_one():
    import os
    assert default_workers() >= 1
    assert default_workers() <= max(1, (os.cpu_count() or 1))
