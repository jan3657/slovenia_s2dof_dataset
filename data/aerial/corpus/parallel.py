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
"""
from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


def default_workers() -> int:
    """Leave two cores for the parent process and the OS.

    A fully-subscribed pool starves the coordinating process, which on this
    pipeline is also the one holding open HTTP sessions.
    """
    return max(1, (os.cpu_count() or 1) - 2)


def ordered_map(fn: Callable[[T], R], items: Sequence[T], *,
                workers: int | None = None, chunksize: int = 4) -> tuple[R, ...]:
    """`tuple(map(fn, items))`, computed in parallel, order preserved."""
    if workers is None:
        workers = default_workers()
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return tuple(fn(item) for item in items)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return tuple(pool.map(fn, items, chunksize=chunksize))
