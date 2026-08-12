"""Apply a pure per-item function across processes, in INPUT order.

QC (`ingest.qc_candidates`) and dedup (`dedup.perceptual_dedup_with_report`)
both need the same thing: a deterministic function applied to every crop
independently, with results back in the order the inputs arrived. That ordering
is not cosmetic - `candidates.parquet` is compared byte-for-byte against the
serial build, so a completion-ordered collect would reorder the table.

`ProcessPoolExecutor.map` already preserves input order. This wraps it so worker
policy has one home, and so `workers=1` runs INLINE rather than spawning a pool:
that is what the determinism tests compare against, and it keeps a debugger and
a traceback useful.

Processes, not threads: the work is CPU-bound numpy and the GIL would serialise
threads. The functions passed here must therefore be module-level and their
arguments picklable.

Those processes are started by `forkserver`, never by `fork`. This map runs
AFTER `fetch_pool`, in a process that by explicit design still holds parked
libcurl/GDAL bodies, the stall watchdog, and the resolver's daemon threads. A
`fork` child inherits the parent's memory - including every held mutex - but
only the calling thread, so a worker landing mid-GDAL or mid-PROJ lock blocks
on a lock no surviving thread can ever release: no traceback, no CPU, no
timeout. `forkserver` forks from a clean single-threaded server captured before
those threads exist, so the child starts with no inherited locks.

`ordered_map_threads` is the same contract over a THREAD pool, for the stages
whose per-item cost is a network wait rather than numpy - WorldCover
refinement, where every worker sits in libcurl. Same ordering guarantee, same
`default_workers()` budget; the choice between them is about what the work
waits on, and both live here so that worker policy has one home either way.
"""
from __future__ import annotations

import multiprocessing
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


def _pool_context() -> multiprocessing.context.BaseContext:
    """The start method every process pool in this pipeline uses.

    One function so the choice has a single home and a test can assert it
    without starting a pool. See the module docstring for why `fork` is a
    deadlock here rather than a preference.
    """
    return multiprocessing.get_context("forkserver")


def default_workers() -> int:
    """Leave two cores for the parent process and the OS.

    A fully-subscribed pool starves the coordinating process, which on this
    pipeline is also the one holding open HTTP sessions.

    The available CPU budget is determined from the scheduler's affinity mask
    (on Linux), not os.cpu_count(), because cgroup limits and taskset can
    constrain a process to fewer cores than the machine has. On a 256-core
    machine cgroup-limited to 32, os.cpu_count() reports 256 but
    os.sched_getaffinity returns 32; using the latter prevents ~8x
    oversubscription and worker starvation.

    An explicit override can be set via AERIAL_WORKERS environment variable:
    if set to a positive integer, that value is returned. Invalid or non-positive
    values are silently ignored in favour of detection, preserving pipeline
    stability in production runs over crashing on a typo.
    """
    # Check for explicit override
    aerial_workers_env = os.environ.get("AERIAL_WORKERS")
    if aerial_workers_env:
        try:
            override = int(aerial_workers_env)
            if override > 0:
                return override
        except ValueError:
            pass  # Fall through to detection

    # Detect available cores: prefer affinity mask (respects cgroups), fall back to cpu_count
    try:
        available = len(os.sched_getaffinity(0))
    except AttributeError:  # not Linux
        available = os.cpu_count() or 1
    return max(1, available - 2)


def ordered_map(fn: Callable[[T], R], items: Sequence[T], *,
                workers: int | None = None, chunksize: int = 4) -> tuple[R, ...]:
    """`tuple(map(fn, items))`, computed in parallel, order preserved."""
    if workers is None:
        workers = default_workers()
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return tuple(fn(item) for item in items)
    with ProcessPoolExecutor(max_workers=workers,
                             mp_context=_pool_context()) as pool:
        return tuple(pool.map(fn, items, chunksize=chunksize))


def ordered_map_threads(fn: Callable[[T], R], items: Sequence[T], *,
                        workers: int | None = None) -> tuple[R, ...]:
    """`tuple(map(fn, items))`, computed on THREADS, order preserved.

    The sibling of `ordered_map` for the other shape of work this pipeline
    does. `ordered_map` runs processes because QC and dedup are CPU-bound
    numpy and the GIL would serialise them. The WorldCover refinement pass is
    the mirror image: every worker spends its time parked in libcurl waiting
    on one ~60 kB range request against a public bucket, which releases the
    GIL, so threads get the full speed-up at none of the process pool's cost.

    Two of those costs are disqualifying here rather than merely unwelcome:

    - The per-cell function closes over an open `rasterio.Env` and an injected
      `read_window` callable. Neither pickles, so `ordered_map` could not
      carry this work at all.
    - The concurrency wanted here is set by how many requests the endpoint and
      the proxy will answer at once, not by how many cores this host has.

    It lives here, next to `ordered_map`, so that worker policy still has ONE
    home - `default_workers()` and its `AERIAL_WORKERS` override apply to both
    - rather than becoming a private pool in a calling module.

    Exceptions from `fn` propagate, as they do from `ordered_map`. A map that
    substituted a default for a failed item would hide precisely the failures
    the refiner has to count.
    """
    from concurrent.futures import ThreadPoolExecutor

    if workers is None:
        workers = default_workers()
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return tuple(fn(item) for item in items)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # `map` yields in SUBMISSION order regardless of which thread finishes
        # first, which is the whole point: the refiner matches labels to cells
        # by position.
        return tuple(pool.map(fn, items))
