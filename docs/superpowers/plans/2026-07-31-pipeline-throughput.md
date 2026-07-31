# Pipeline Throughput Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut a 250,000-crop acquisition from ~13 days to ~23 hours by parallelising four independent stages, without changing any output byte we did not deliberately choose to change.

**Architecture:** Four independent changes to an existing, working pipeline. One new module (`corpus/parallel.py`) provides an order-preserving process-pool map, used by QC and dedup. Fetch gains a per-host semaphore so eight sources are served concurrently while no single host exceeds the Phase 0 knee of 8. Scene labelling moves to an A100. Calibration is capped to a seeded sample. Stage barriers, sidecar resumability, and the report schema are untouched.

**Tech Stack:** Python 3.11, numpy, PIL, `concurrent.futures`, PyTorch 2.11 + open_clip (CUDA 13, 5× A100-40GB available), pytest.

**Spec:** `docs/superpowers/specs/2026-07-31-pipeline-throughput-design.md`

## Global Constraints

- **No test may reach the network.** Unit tests use fakes; live paths are integration-only and opt-in.
- **None of the 1,329 existing tests may be weakened, skipped, or deleted** to accommodate this work. Baseline: `python -m pytest data/aerial -q` → `1329 passed, 3 skipped`.
- **Run the full suite before every commit.** Not a subset.
- **Byte-identical outputs.** `candidates.parquet`, QC verdicts, dedup groups, and crop pixels must be identical to the serial build. The single deliberate exception is GPU label numerics (spec D4).
- **Results collect by input index, never by completion order.**
- **Determinism test per parallel stage:** serial output must equal parallel output on a fixed input set.
- Absolute paths in all commands. Repo root: `/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset`.
- Commit messages follow the existing house style: a `subsystem: imperative summary` subject line, then prose explaining *why*, and end with `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`.

---

## File Structure

| File | Responsibility |
|---|---|
| `data/aerial/corpus/parallel.py` (**create**) | Order-preserving process-pool map; the one home for worker-count policy |
| `data/aerial/tests/test_corpus_parallel.py` (**create**) | Determinism and ordering tests for the above |
| `data/aerial/corpus/fetch.py` (**modify**) | Per-host semaphore scheduling; `workers` becomes per-host |
| `data/aerial/corpus/ingest.py` (**modify**) | `qc_candidates` runs through the pool |
| `data/aerial/corpus/dedup.py` (**modify**) | Representative pHashes computed through the pool |
| `data/aerial/corpus/label_scene.py` (**modify**) | Device selection for batched inference |
| `scripts/smoke_build.py` (**modify**) | Calibration sampling; `--device` and `--qc-workers` flags |
| `data/aerial/tests/test_corpus_fetch.py` (**modify**) | Per-host concurrency test |
| `data/aerial/tests/test_corpus_ingest.py` (**modify**) | QC determinism test |
| `data/aerial/tests/test_corpus_dedup.py` (**modify**) | Dedup determinism test |
| `data/aerial/tests/test_corpus_label_scene.py` (**modify**) | Device-selection test |

---

## Task 1: Order-preserving parallel map

**Files:**
- Create: `data/aerial/corpus/parallel.py`
- Test: `data/aerial/tests/test_corpus_parallel.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `ordered_map(fn, items, *, workers=None, chunksize=4) -> tuple`, and `default_workers() -> int`. Tasks 3 and 4 both import these.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_parallel.py`. The worker function must be module-level — a closure or lambda cannot be pickled to a subprocess, and that is the single most common way this change breaks.

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
python -m pytest data/aerial/tests/test_corpus_parallel.py -q
```
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.parallel'`.

- [ ] **Step 3: Write minimal implementation**

Create `data/aerial/corpus/parallel.py`:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_corpus_parallel.py -q
```
Expected: 5 passed.

- [ ] **Step 5: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1334 passed, 3 skipped` (1329 + 5 new).

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/parallel.py data/aerial/tests/test_corpus_parallel.py
git commit -m "corpus/parallel: one home for the process pool, and input order is the contract

QC and dedup both need the same thing - a pure function over every crop, results
back in input order, because candidates.parquet is compared byte-for-byte
against the serial build. ProcessPoolExecutor.map already preserves order; this
wraps it so worker policy lives in one place and workers=1 runs inline, which is
what the determinism tests compare against.

The ordering test uses a descending sleep so the first item finishes last: a
completion-ordered implementation fails it.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 2: Per-host fetch concurrency

**Files:**
- Modify: `data/aerial/corpus/fetch.py:443-445` (the `DEFAULT_WORKERS` constant and its comment), `data/aerial/corpus/fetch.py:496-577` (`fetch_pool`)
- Test: `data/aerial/tests/test_corpus_fetch.py`

**Interfaces:**
- Consumes: `PoolEntry.href` (`plan_pool.py:143`) for host identity; existing `crop_group_key` / `entry_tile_keys` from `tile_cache.py:84,90`.
- Produces: `host_of(entry) -> str`; `fetch_pool(..., workers: int = DEFAULT_WORKERS, max_in_flight: int | None = None)` where `workers` now means **per host**.

**Why the signature stays compatible:** every existing caller and test passes `workers=N` and uses a single fake host, where "N per host" and "N globally" are the same behaviour. No existing test should need editing.

- [ ] **Step 1: Write the failing test**

Add to `data/aerial/tests/test_corpus_fetch.py`:

```python
def test_no_host_exceeds_its_limit_while_hosts_run_concurrently(tmp_path):
    """Eight per host, all hosts at once - the Phase 0 knee is per endpoint.

    Records enter/exit around every read and asserts two things at once: no host
    ever exceeds `workers` in flight, and at least two hosts are in flight at the
    same moment. The second half is what fails on the old global-cap code.
    """
    import threading
    from data.aerial.corpus.fetch import fetch_pool, host_of

    live: dict[str, int] = {}
    peak: dict[str, int] = {}
    hosts_together = [0]
    lock = threading.Lock()

    class _Raster:
        def __init__(self, host):
            self.host = host

        def read_native(self, req, *, transport):
            with lock:
                live[self.host] = live.get(self.host, 0) + 1
                peak[self.host] = max(peak.get(self.host, 0), live[self.host])
                hosts_together[0] = max(hosts_together[0],
                                        sum(1 for v in live.values() if v > 0))
            time.sleep(0.02)
            with lock:
                live[self.host] -= 1
            return _fake_read(req)

    entries = []
    for h in ("a.example", "b.example", "c.example"):
        for i in range(12):
            entries.append(_entry(crop_id=f"{h}-{i}", href=f"https://{h}/x/{i}.tif"))

    fetch_pool(entries, driver_for=lambda e: (_Raster(host_of(e)), _FakeTransport()),
               out_root=tmp_path, workers=4)

    assert max(peak.values()) <= 4, f"a host exceeded its limit: {peak}"
    assert hosts_together[0] >= 2, "hosts were serialised; the cap is still global"
```

`_entry`, `_fake_read` and `_FakeTransport` are the fixtures already used elsewhere in this file — reuse them rather than writing new ones, and extend `_entry` with an `href` keyword if it does not already take one.

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_corpus_fetch.py::test_no_host_exceeds_its_limit_while_hosts_run_concurrently -q
```
Expected: FAIL — `ImportError: cannot import name 'host_of'`.

- [ ] **Step 3: Write minimal implementation**

In `data/aerial/corpus/fetch.py`, replace the `DEFAULT_WORKERS` comment and constant:

```python
# 8 is the measured concurrency knee for OGC routes (Phase 0 throughput
# spike) - and it is a property of ONE ENDPOINT, not of the run. Applying it
# globally left seven sources idle while one was served. It is now the
# PER-HOST limit; `max_in_flight` bounds the total.
DEFAULT_WORKERS = 8
```

Add near `crop_group_key`'s import site:

```python
def host_of(entry) -> str:
    """The URL authority a fetch will actually contact.

    Two products served by one agency share a limit, which is the point: the
    politeness budget belongs to the endpoint, not to our source ids.
    """
    from urllib.parse import urlsplit

    return urlsplit(getattr(entry, "href", "") or "").netloc or entry.source_id
```

In `fetch_pool`, add `max_in_flight: int | None = None` to the signature, and replace the scheduling block:

```python
    sems: dict[str, threading.Semaphore] = {}
    sems_lock = threading.Lock()

    def semaphore_for(host: str) -> threading.Semaphore:
        with sems_lock:
            sem = sems.get(host)
            if sem is None:
                sem = sems[host] = threading.Semaphore(max(1, workers))
            return sem

    def one_group(item) -> list[FetchOutcome]:
        key, group = item
        # One driver pair per group, not per crop: a rasterio handle and an
        # HTTP session are not safe to share across threads, but a group runs
        # entirely in one thread.
        with semaphore_for(host_of(group[0])):
            raster, transport = driver_for(group[0])
            try:
                return [fetch_crop(entry, raster=raster, transport=transport,
                                   out_root=out_root, tile_cache=tile_cache)
                        for entry in group]
            finally:
                if discard_after_group:
                    with counter_lock:
                        for tile_key in entry_tile_keys(group[0]):
                            outstanding[tile_key] -= 1
                            if outstanding[tile_key] <= 0:
                                tile_cache.discard(tile_key)

    hosts = {host_of(group[0]) for _, group in ordered}
    if max_in_flight is None:
        max_in_flight = max(1, workers) * max(1, len(hosts))
    threads = max(1, min(max_in_flight, len(ordered)))

    with ThreadPoolExecutor(max_workers=threads) as pool:
        outcomes = [o for chunk in pool.map(one_group, ordered) for o in chunk]
```

Note the semaphore wraps `driver_for` as well as the reads: constructing a driver opens the HTTP session, which is already contact with the host.

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_corpus_fetch.py -q
```
Expected: all pass, including the new test.

- [ ] **Step 5: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1335 passed, 3 skipped`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/fetch.py data/aerial/tests/test_corpus_fetch.py
git commit -m "corpus/fetch: the knee is per endpoint, so the cap must be too

DEFAULT_WORKERS = 8 was measured in Phase 0 as one endpoint's concurrency knee,
then applied as a single global cap across eight independent sources - so seven
agencies idled while one was served. Fetch is 65% of a 250k run and this alone
projects 148 h down to ~18.6 h.

`workers` now means per host, with a per-host semaphore and a total bounded by
max_in_flight. No agency sees more load than Phase 0 measured as safe, and every
existing caller keeps its behaviour: with one host, N per host IS N globally.

The semaphore covers driver construction, not just the reads - opening the HTTP
session is already contact with the host.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 3: QC in a process pool

**Files:**
- Modify: `data/aerial/corpus/ingest.py:51-71` (`qc_candidates`), and its call site at `data/aerial/corpus/ingest.py:135`
- Test: `data/aerial/tests/test_corpus_ingest.py`

**Interfaces:**
- Consumes: `ordered_map` from Task 1; `load_rgb`/`load_valid_mask` (`fetch.py:256,261`); `run_qc`; `IngestRecord.to_candidate`.
- Produces: `qc_candidates(records, *, out_root, workers=None) -> tuple[CropCandidate, ...]` — unchanged return type and ordering.

- [ ] **Step 1: Write the failing test**

Add to `data/aerial/tests/test_corpus_ingest.py`:

```python
def test_parallel_qc_returns_exactly_what_serial_qc_returns(tmp_path):
    """The invariant that makes 'faster without affecting quality' checkable.

    Same records, same out_root, one worker versus four - the full CropCandidate
    tuple must be equal, field for field and in the same order, because
    candidates.parquet is built straight from it.
    """
    from data.aerial.corpus.ingest import qc_candidates

    records = _written_records(tmp_path, n=9)

    serial = qc_candidates(records, out_root=tmp_path, workers=1)
    parallel = qc_candidates(records, out_root=tmp_path, workers=4)

    assert parallel == serial
    assert [c.crop_id for c in parallel] == [r.crop_id for r in records]
```

`_written_records(tmp_path, n)` must write `n` real crop PNGs plus their valid masks and sidecars under `tmp_path` and return the `IngestRecord`s, reusing whatever helper this test module already has for writing a crop. If none exists, build one from the existing single-crop fixture — the records must be genuinely loadable, because the point of the test is that the subprocess can load them.

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_corpus_ingest.py::test_parallel_qc_returns_exactly_what_serial_qc_returns -q
```
Expected: FAIL — `TypeError: qc_candidates() got an unexpected keyword argument 'workers'`.

- [ ] **Step 3: Write minimal implementation**

In `data/aerial/corpus/ingest.py`, add the module-level worker and rewrite the loop. The worker must be module-level so it can be pickled.

```python
def _qc_one(args: tuple[Path, IngestRecord]) -> CropCandidate:
    """One crop's QC. Module-level and pure so it can cross a process boundary."""
    out_root, record = args
    rgb = load_rgb(out_root, record)
    valid = load_valid_mask(out_root, record)
    # Both: `provenance` is the primary read, which is what the shipped
    # candidate table carries; `provenances` is every read the crop was
    # assembled from, which is what the orthorectification check has to
    # measure. Handing it the primary alone reads the other tiles' share
    # of a mosaicked crop as missing ground - 48 of 242 crops on the first
    # complete live run, including all 14 ch_swisstopo.
    verdict = run_qc(rgb, valid, geometry=record.geometry,
                     provenance=record.provenance, bbox=record.bbox,
                     provenances=record.provenances or (record.provenance,))
    return record.to_candidate(
        qc_status=verdict.status, qc_reasons=verdict.reasons,
        quality_score=verdict.score, dedup_group="", dedup_survivor=False)


def qc_candidates(records: Sequence[IngestRecord], *,
                  out_root: Path,
                  workers: int | None = None) -> tuple[CropCandidate, ...]:
    """Run the full §9 check suite over every ingested crop and turn each into
    a `CropCandidate`. Dedup fields are left blank for the dedup stage.

    Parallel across processes: at 1.9 s/crop this was the largest serial cost in
    the pipeline, 132.6 h at 250k. Results come back in input order, so
    `candidates.parquet` is byte-identical to the serial build.
    """
    return ordered_map(_qc_one, [(out_root, r) for r in records], workers=workers)
```

Add the import at the top of the file:

```python
from data.aerial.corpus.parallel import ordered_map
```

Thread `workers` through the `run_ingest` call site at line 135:

```python
    candidates = qc_candidates(report.records, out_root=out_root,
                               workers=qc_workers)
```

and add `qc_workers: int | None = None` to `run_ingest`'s signature.

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_corpus_ingest.py -q
```
Expected: all pass.

- [ ] **Step 5: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1336 passed, 3 skipped`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/ingest.py data/aerial/tests/test_corpus_ingest.py
git commit -m "corpus/ingest: QC was the biggest serial cost in the pipeline

Measured at 1.910 s/crop on the warm smoke run - 132.6 h of a 250k build, more
than the whole fetch stage once fetch goes per-host. The loop was already pure
per crop: decode, run_qc, to_candidate, append.

Now runs through corpus.parallel.ordered_map, so results come back in INPUT
order and candidates.parquet is byte-identical to the serial build. The test
asserts exactly that: workers=1 and workers=4 produce equal CropCandidate
tuples. 132.6 h -> ~4.1 h on 32 cores.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 4: Parallel dedup representative hashes

**Files:**
- Modify: `data/aerial/corpus/dedup.py:518-580` (`perceptual_dedup_with_report`), `data/aerial/corpus/dedup.py:611` (`dedup_with_report`)
- Test: `data/aerial/tests/test_corpus_dedup.py`

**Interfaces:**
- Consumes: `ordered_map` from Task 1; existing `phash_for`, `phash_buckets`, `png_loader`.
- Produces: `perceptual_dedup_with_report(..., hashes: Mapping[str, int] | None = None)` — when supplied, used instead of computing; otherwise unchanged behaviour.

**Scope note — read before implementing.** Only the unconditional decode + `phash_for` over representatives is parallelised. **Do not precompute embeddings.** Both live runs report `embeddings_computed: 0` and `pairs_compared: 2`: every pair fails the pHash gate first, so eager precompute would add ~11 h of work at 250k to parallelise a path that never executes. Leave the lazy `embed(...)` call exactly where it is. `phash_buckets`, the pair loop and the union-find also stay serial — microseconds, and the union-find is order-sensitive.

- [ ] **Step 1: Write the failing test**

Add to `data/aerial/tests/test_corpus_dedup.py`:

```python
def test_precomputed_hashes_give_the_same_groups_as_computing_them_inline(tmp_path):
    """Parallel pHash must not move a single dedup group.

    Computes the representative hashes up front (as dedup_with_report now does)
    and passes them in; the resulting groups, survivors and report must equal
    what the inline path produces.
    """
    from data.aerial.corpus.dedup import (perceptual_dedup_with_report,
                                          phash_for, png_loader)

    rows = _candidates_over_distinct_ground(tmp_path, n=8)
    ratings = _ratings_for(rows)
    loader = png_loader(tmp_path)

    inline, inline_report = perceptual_dedup_with_report(
        rows, ratings=ratings, image_loader=loader)

    representatives = _representatives_of(rows, ratings)
    hashes = {gid: phash_for(loader(rep)) for gid, rep in representatives.items()}
    supplied, supplied_report = perceptual_dedup_with_report(
        rows, ratings=ratings, image_loader=loader, hashes=hashes)

    assert supplied == inline
    assert supplied_report.as_dict() == inline_report.as_dict()
```

`_candidates_over_distinct_ground`, `_ratings_for` and `_representatives_of` should reuse this module's existing fixtures; `_representatives_of` mirrors the `min(group, key=lambda r: first_wins_key(r, ratings))` selection already in `perceptual_dedup_with_report`.

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_corpus_dedup.py::test_precomputed_hashes_give_the_same_groups_as_computing_them_inline -q
```
Expected: FAIL — `TypeError: perceptual_dedup_with_report() got an unexpected keyword argument 'hashes'`.

- [ ] **Step 3: Write minimal implementation**

In `data/aerial/corpus/dedup.py`, add the module-level worker:

```python
def _phash_one(args: tuple[Path, str]) -> tuple[str, int]:
    """One representative's pHash. Module-level and pure so it can be pickled.

    Keyed on the PNG path rather than the crop id, matching `png_loader`: a crop
    id is unique per lattice cell, not per file.
    """
    out_root, png_path = args
    with Image.open(Path(out_root) / png_path) as im:
        return png_path, phash_for(np.asarray(im.convert("RGB")))
```

Add the `hashes` parameter to `perceptual_dedup_with_report` and use it when given:

```python
                                 hashes: Mapping[str, int] | None = None,
```

then replace the hash construction:

```python
    if hashes is None:
        hashes = {gid: phash_for(image_loader(rep))
                  for gid, rep in representatives.items()}
```

In `dedup_with_report`, precompute them in parallel before delegating. Add `out_root` and `workers` parameters, and compute only when `out_root` is supplied so existing callers that pass only a loader keep working:

```python
    hashes = None
    if out_root is not None:
        representatives = {gid: min(group, key=lambda r: first_wins_key(r, ratings))
                           for gid, group in _members_by_group(rows).items()}
        by_path = ordered_map(
            _phash_one,
            [(out_root, rep.png_path) for rep in representatives.values()],
            workers=workers)
        path_to_hash = dict(by_path)
        hashes = {gid: path_to_hash[rep.png_path]
                  for gid, rep in representatives.items()}
```

Factor the `members`/`representatives` construction that `perceptual_dedup_with_report` already does into a module-level `_members_by_group(rows)` helper and use it in both places, so the two cannot drift apart.

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_corpus_dedup.py -q
```
Expected: all pass.

- [ ] **Step 5: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1337 passed, 3 skipped`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/dedup.py data/aerial/tests/test_corpus_dedup.py
git commit -m "corpus/dedup: parallelise the hash every representative needs, and nothing else

The unconditional work is one decode plus phash_for per representative, 47 ms a
crop, 3.3 h at 250k. That now runs through the process pool.

Deliberately NOT precomputing embeddings. Both live runs report
embeddings_computed: 0 and pairs_compared: 2 - every pair fails the pHash gate
before an embedding is requested - so eager precompute would add ~11 h at 250k
to parallelise a path that never runs. The lazy embed() call stays where it is.

phash_buckets, the pair loop and the union-find stay serial: microseconds, and
the union-find is order-sensitive, so parallelising it could move a group for no
gain. The test asserts supplied hashes give byte-equal groups and report.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 5: GPU scene labelling

**Files:**
- Modify: `data/aerial/corpus/label_scene.py` (add `select_device`, thread `device` through `load_remoteclip`)
- Modify: `scripts/smoke_build.py` (add `--device`)
- Test: `data/aerial/tests/test_corpus_label_scene.py`

**Interfaces:**
- Consumes: existing `image_embeddings(model, preprocess, png_paths, device="cpu", batch_size=32)` and `text_embeddings(model, tokenizer, table, device="cpu")` — both already take `device`, so this is wiring, not new inference code.
- Produces: `select_device(requested: str | None = None) -> str` returning `"cuda"` or `"cpu"`.

- [ ] **Step 1: Write the failing test**

Add to `data/aerial/tests/test_corpus_label_scene.py`:

```python
def test_select_device_prefers_cuda_when_present_and_falls_back_when_not(monkeypatch):
    """No GPU on a contributor's laptop must not mean a failing suite."""
    from data.aerial.corpus import label_scene

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: True)
    assert label_scene.select_device() == "cuda"

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: False)
    assert label_scene.select_device() == "cpu"


def test_an_explicit_device_request_is_honoured_even_without_cuda(monkeypatch):
    """An explicit --device is an instruction, not a hint: it must not be
    silently downgraded, or a run that was meant to be reproducible on GPU
    would quietly produce CPU numbers instead."""
    from data.aerial.corpus import label_scene

    monkeypatch.setattr(label_scene, "_cuda_is_available", lambda: False)
    assert label_scene.select_device("cuda") == "cuda"
    assert label_scene.select_device("cpu") == "cpu"
```

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_corpus_label_scene.py -k select_device -q
```
Expected: FAIL — `AttributeError: module ... has no attribute 'select_device'`.

- [ ] **Step 3: Write minimal implementation**

In `data/aerial/corpus/label_scene.py`:

```python
def _cuda_is_available() -> bool:
    """Indirected so the selection logic is testable without a GPU."""
    try:
        import torch
    except ImportError:
        return False
    return bool(torch.cuda.is_available())


def select_device(requested: str | None = None) -> str:
    """Where inference runs. An explicit request is honoured verbatim.

    GPU float kernels differ from CPU in the last few decimals, so a crop with a
    small top1-top2 margin can change family between devices. The GPU is the
    production path (design D4) and the committed fixture is built from it; the
    crops that can flip are exactly the ones `low_margin` already disputes. An
    explicit request is therefore never silently downgraded - a run that was
    meant to be reproducible on GPU must fail loudly, not produce CPU numbers.
    """
    if requested:
        return requested
    return "cuda" if _cuda_is_available() else "cpu"
```

Thread `device` into `load_remoteclip` so the model lands on the right device (`model.to(device)` after the state dict is verified — verification must still happen on the loaded state, not after the move), and pass `select_device(...)` through the labelling call site in `scripts/smoke_build.py`, adding:

```python
    parser.add_argument("--device", default=None,
                        help="cuda or cpu; default picks cuda when available")
```

Record the resolved device and dtype in the report alongside `arch` and `checkpoint_sha256`:

```python
    report["scene"]["device"] = device
```

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_corpus_label_scene.py -q
```
Expected: all pass.

- [ ] **Step 5: Rebuild the validation fixture on GPU and re-verify accuracy**

The committed fixture was built on CPU. Rebuild it on the production device and confirm the accuracy has not regressed:

```bash
python scripts/build_scene_validation_fixture.py --device cuda
python -m pytest data/aerial/tests/test_corpus_scene_truth.py -q
```
Expected: the truth tests pass. If accuracy moved by more than one crop in either direction, **stop and report it** rather than adjusting a threshold — that would mean the device change did more than perturb near-ties.

- [ ] **Step 6: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1339 passed, 3 skipped`.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/corpus/label_scene.py scripts/smoke_build.py scripts/build_scene_validation_fixture.py data/aerial/tests/test_corpus_label_scene.py data/aerial/tests/scene_validation_fixture.npz
git commit -m "corpus/scene: label on the A100, and say which device did it

Serial CPU inference at 0.65 s/crop is 45 h of a 250k run, against five idle
A100-40GBs. image_embeddings and text_embeddings already took a device, so this
is wiring plus a device choice.

The GPU is the production path (design D4): its float kernels differ from CPU in
the last few decimals, so a crop with a small top1-top2 margin can change family.
Those are exactly the crops low_margin already disputes and excludes from quota
units. The fixture is rebuilt from the GPU path and the report records the
device, so a run is reproducible on like hardware.

An explicit --device is honoured verbatim rather than downgraded: a run meant to
be reproducible on GPU must fail loudly, not quietly produce CPU numbers.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 6: Bound calibration to a seeded sample

**Files:**
- Modify: `scripts/smoke_build.py:644-712` (`dedup_measurements`)
- Test: `data/aerial/tests/test_smoke_build.py` (create if this module has no test file; otherwise add to the existing one)

**Interfaces:**
- Consumes: existing `dedup_measurements(candidates, out_root, report)`.
- Produces: `dedup_measurements(candidates, out_root, report, *, sample: int = 2000, seed: int = 20260731)`.

- [ ] **Step 1: Write the failing test**

```python
def test_calibration_pair_count_is_bounded_by_the_sample(tmp_path):
    """All-pairs is 31bn at 250k. The sample is what keeps it finite.

    Also asserts the seed reproduces the same sample, because a calibration
    number nobody can reproduce is not a measurement.
    """
    from scripts.smoke_build import dedup_measurements

    rows = _passing_candidates(tmp_path, n=40)

    a: dict = {}
    dedup_measurements(rows, tmp_path, a, sample=10, seed=7)
    b: dict = {}
    dedup_measurements(rows, tmp_path, b, sample=10, seed=7)

    assert a["dedup_measurement"]["crops_compared"] == 10
    assert a["dedup_measurement"]["phash_hamming"]["n"] == 10 * 9 // 2
    assert a["dedup_measurement"]["sample_seed"] == 7
    assert a["dedup_measurement"] == b["dedup_measurement"]
```

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_smoke_build.py -k calibration -q
```
Expected: FAIL — `TypeError: dedup_measurements() got an unexpected keyword argument 'sample'`.

- [ ] **Step 3: Write minimal implementation**

In `scripts/smoke_build.py`, change the signature and subsample `rows` after the per-file collapse and before hashing:

```python
def dedup_measurements(candidates, out_root: Path, report: dict, *,
                       sample: int = 2000, seed: int = 20260731) -> None:
```

after `rows = list(seen.values())` and the `collapsed` count:

```python
    # All pairs is the point of this measurement and also its limit: 250k crops
    # is 31 billion pairs. A seeded sample keeps the distribution meaningful and
    # the run finite. The existing dedup_gaps caveat already warns this sample is
    # small and geographically clustered; recording the seed makes it auditable.
    population = len(rows)
    if population > sample:
        rows = random.Random(seed).sample(rows, sample)
```

and add to the emitted payload:

```python
        "sample_seed": seed,
        "sampled_from": population,
```

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_smoke_build.py -q
```
Expected: all pass.

- [ ] **Step 5: Run the full suite**

```bash
python -m pytest data/aerial -q
```
Expected: `1340 passed, 3 skipped`.

- [ ] **Step 6: Commit**

```bash
git add scripts/smoke_build.py data/aerial/tests/test_smoke_build.py
git commit -m "smoke_build: calibration samples, because all-pairs is 31bn at 250k

dedup_measurements compares every pair on purpose - that is what makes it a
distribution and not a spot check. It is also the one place in this pipeline
that really is O(n^2): 250k crops is 31 billion pairs.

It now samples a bounded, seeded subset and records both the seed and the
population it was drawn from, so the number is reproducible and an auditor can
see what it did not look at. Thresholds are distributional; they do not need
every pair.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 7: End-to-end verification on real crops

**Files:** none modified — this task only measures and reports.

- [ ] **Step 1: Re-run the smoke build with the new paths**

```bash
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
python scripts/smoke_build.py --limit 300 --out /tmp/corpus_smoke_parallel \
  --seed 20260731 2>&1 | tail -30
```

- [ ] **Step 2: Assert the outputs are unchanged**

Compare against `data/aerial/corpus_smoke/` — the committed run from before this work:

```bash
python - <<'PY'
import pandas as pd
a = pd.read_parquet("data/aerial/corpus_smoke/candidates.parquet")
b = pd.read_parquet("/tmp/corpus_smoke_parallel/candidates.parquet")
cols = [c for c in a.columns if c != "png_path"]
assert list(a.crop_id) == list(b.crop_id), "crop order changed"
mismatch = [c for c in cols if not a[c].equals(b[c])]
print("columns that differ:", mismatch or "NONE")
PY
```

Expected: `NONE`. Scene family columns are the one permitted exception (spec D4, GPU numerics); if any *other* column differs, stop and report — a parallelisation changed an output, which is exactly what this plan forbids.

- [ ] **Step 3: Record the measured speedup**

Read `timings` from both reports and report the real per-stage numbers against the projection (fetch 148 h → ~18.6 h, QC 132.6 h → ~4.1 h, dedup 3.3 h → ~0.10 h, label 45 h → minutes, all at 250k).

State plainly whether the projection held. A projection that missed is information, not a failure to hide.

- [ ] **Step 4: Commit the measurement**

Write the before/after table into `.superpowers/sdd/throughput-report.md` and commit it.

---

## Self-Review

**Spec coverage:** D1 → Task 2. D2 → Task 3. D3 → Task 4. D4 → Task 5. D5 → Task 6. D6 (no streaming) → nothing to build, correctly absent. §3 invariants → Tasks 3, 4 determinism tests plus Task 7 Step 2. §4 testing → per-task tests plus Task 7.

**Placeholder scan:** none — every code step carries real code; fixture helpers name the existing fixtures to reuse and say what they must produce.

**Type consistency:** `ordered_map`/`default_workers` (Task 1) are consumed with identical signatures in Tasks 3 and 4. `host_of` (Task 2) is used in Task 2's test only. `select_device` (Task 5) returns `str`, consumed by `smoke_build`. `hashes` is `Mapping[str, int]` keyed by `dedup_group` id in both producer and consumer.

**Known risk:** Tasks 3 and 4 depend on test fixtures whose exact names must be confirmed in the target test modules before writing. If a helper does not exist, build it from that module's existing single-crop fixture rather than inventing a new style.
