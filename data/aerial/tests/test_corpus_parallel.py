"""Ordering and determinism for the shared process-pool map.

`candidates.parquet` is compared byte-for-byte against the serial build, so the
only property that matters here is that parallel output equals serial output
element for element, whatever order the workers happen to finish in.
"""
import os
import time
from unittest import mock

from data.aerial.corpus import parallel
from data.aerial.corpus.parallel import (
    default_workers, ordered_map, ordered_map_threads)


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


def test_pool_does_not_fork_the_parent_process():
    """`fork` from this parent is a deadlock, not a style preference.

    `ordered_map` runs AFTER `fetch_pool`, in a process that by explicit design
    still holds parked libcurl/GDAL bodies (`fetch.py`: "THE RUN COMPLETES ...
    WITH THREADS STILL PARKED"), plus the stall watchdog and the resolver's
    daemons. A child forked from a multithreaded parent inherits the memory of
    every mutex but only the calling thread, so a worker that lands mid-GDAL or
    mid-PROJ lock waits on a lock no surviving thread can release: no
    traceback, no CPU, no timeout.

    `forkserver` forks from a clean single-threaded server started before the
    threads exist, which is why it is the fix rather than a preference.
    """
    ctx = parallel._pool_context()
    assert ctx.get_start_method() == "forkserver"


# --- the thread-pool sibling ------------------------------------------------
#
# `ordered_map` is processes, for the CPU-bound numpy that QC and dedup do.
# The WorldCover refinement pass is the opposite shape - every worker sits in
# libcurl waiting on one 60 kB range request - so it wants threads, and it
# wants them from here rather than from a fourth private pool.


def test_thread_map_output_is_in_input_order_not_completion_order():
    items = list(range(20))
    assert ordered_map_threads(_slow_square, items, workers=4) == tuple(
        n * n for n in items)


def test_thread_map_result_equals_the_serial_result():
    """The determinism the pool path rests on: a parallel refinement must give
    the same labels, in the same places, as the serial one."""
    items = list(range(20))
    assert ordered_map_threads(_slow_square, items, workers=8) == tuple(
        map(_slow_square, items))


def test_thread_map_with_one_worker_runs_inline():
    """`workers=1` spawns nothing, so a traceback stays readable and the
    refiner's shedding test can drive it without a pool in the way."""
    assert ordered_map_threads(_identity, [1, 2, 3], workers=1) == (1, 2, 3)


def test_thread_map_allows_a_closure_the_process_pool_could_not_pickle():
    """The reason this exists at all: the refiner's per-cell function closes
    over an open `rasterio.Env` and a `read_window` callable, neither of which
    survives a pickle - so `ordered_map`'s process pool cannot carry it."""
    captured = []

    def close_over_it(n):
        captured.append(n)
        return n * 2

    assert ordered_map_threads(close_over_it, [1, 2, 3], workers=4) == (2, 4, 6)
    assert sorted(captured) == [1, 2, 3]


def test_thread_map_is_empty_safe():
    assert ordered_map_threads(_identity, [], workers=4) == ()


def test_thread_map_propagates_a_worker_exception():
    """It does NOT swallow failures. The refiner needs to see the exception to
    decide whether the cell is undecided or the endpoint is dead; a map that
    quietly returned a default is exactly the silent starvation this project
    has closed four of."""
    import pytest

    def boom(n):
        if n == 2:
            raise ValueError("no")
        return n

    with pytest.raises(ValueError):
        ordered_map_threads(boom, [1, 2, 3], workers=4)


def test_default_workers_leaves_headroom_and_is_at_least_one():
    import os
    assert default_workers() >= 1
    assert default_workers() <= max(1, (os.cpu_count() or 1))


def test_default_workers_respects_aerial_workers_override(monkeypatch):
    """Valid AERIAL_WORKERS environment variable overrides detected value."""
    monkeypatch.setenv("AERIAL_WORKERS", "16")
    assert default_workers() == 16


def test_default_workers_ignores_invalid_aerial_workers(monkeypatch):
    """Invalid AERIAL_WORKERS values fall back to detection."""
    # Monkeypatch both sched_getaffinity and cpu_count to ensure fallback detection
    monkeypatch.setenv("AERIAL_WORKERS", "banana")
    with mock.patch("os.sched_getaffinity") as mock_affinity:
        mock_affinity.return_value = {0, 1, 2, 3, 4, 5, 6, 7}  # 8 cpus
        result = default_workers()
        assert result == 6  # 8 - 2


def test_default_workers_ignores_zero_or_negative_aerial_workers(monkeypatch):
    """Non-positive AERIAL_WORKERS values fall back to detection."""
    for bad_value in ["0", "-4", "-1"]:
        monkeypatch.setenv("AERIAL_WORKERS", bad_value)
        with mock.patch("os.sched_getaffinity") as mock_affinity:
            mock_affinity.return_value = {0, 1, 2, 3}  # 4 cpus
            result = default_workers()
            assert result == 2  # 4 - 2


def test_default_workers_prefers_affinity_mask_over_cpu_count(monkeypatch):
    """Affinity mask takes priority over os.cpu_count().

    This is the test that would have caught the original bug on a 256-core
    machine cgroup-limited to 32. Verify that affinity (32) is used, not
    cpu_count (256).
    """
    monkeypatch.delenv("AERIAL_WORKERS", raising=False)
    with mock.patch("os.sched_getaffinity") as mock_affinity, \
         mock.patch("os.cpu_count") as mock_cpu_count:
        # Simulate 256-core machine limited to 32 via cgroup
        mock_affinity.return_value = set(range(32))  # 32 cpus available
        mock_cpu_count.return_value = 256  # But os.cpu_count says 256
        result = default_workers()
        # Should use affinity (32), not cpu_count (256)
        assert result == 30  # 32 - 2
        # Verify that affinity was called and cpu_count was NOT called
        mock_affinity.assert_called()
        mock_cpu_count.assert_not_called()


def test_default_workers_result_is_always_at_least_one():
    """Result is never less than 1, even with tiny affinity masks."""
    with mock.patch("os.sched_getaffinity") as mock_affinity:
        mock_affinity.return_value = {0}  # Only 1 cpu
        result = default_workers()
        assert result >= 1
