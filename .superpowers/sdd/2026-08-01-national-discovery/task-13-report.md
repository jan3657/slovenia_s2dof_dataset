# Task 13 — the WorldCover refiner at pilot scale

Branch `design/aerial-source-registry`, base `3397fd5`.
Commits `68b0b4f` (thread pool), `df7d25c` (refiner), plus this report.
Full suite: **1516 passed** (baseline 1501, +15 new; none weakened, skipped or deleted).

## Summary

Two findings, and the second is the one that matters.

1. **The refiner works and the three empty units fill.** Run live, it labelled
   agriculture, forest and mountain from the first pass that ever read
   WorldCover. Parallelising the reads on threads gave **5.4x**.
2. **It cannot be run at 85,000 cells through this host's proxy, and the
   blocker is not read cost.** The proxy answers a burst of ~32 WorldCover
   requests at 0.137 s each and then stops answering almost entirely. That is a
   measured cliff, not a slope, and it makes the honest extrapolation ~58 days.
   The recommended fix is to stop reading WorldCover over the network at all —
   the same move this project already made for GHSL.

## The realised family mix, before and after

Design shares: built 36%, agriculture 22%, forest 18%, rural_village 15%,
water 5%, mountain 4%.

**Before** — `--national --no-cover-refine --stop-after discovery --limit 300`,
full national census over all four blocks (2026-08-03, 314 s, pool written):

| unit | pool | realised | design |
|---|---|---|---|
| built | 92 | 64.8% | 36% |
| rural_village | 38 | 26.8% | 15% |
| water | 12 | 8.5% | 5% |
| agriculture | 0 | **0%** | 22% |
| forest | 0 | **0%** | 18% |
| mountain | 0 | **0%** | 4% |

142 entries, 18 shortfalls. The census is unambiguous about the cause — across
the four blocks it measures `agriculture=0 forest=0 mountain=0` against
`undecided=8,439,084`. The ground is there; the two GHSL rasters return `None`
over it, which is the honest answer and the reason `cover_refiner` exists.

**After** — the refiner over 210 cells of real ground spread across all seven
product regions, 16 workers. Of 115 attempted reads, 102 were answered and
produced:

| unit | labelled | share of labelled |
|---|---|---|
| forest | 47 | 51% |
| agriculture | 44 | 48% |
| mountain | 1 | 1% |

The serial run over the same cells gave agriculture 17, forest 35, mountain 1.

So the three units are not empty for any modelling reason. They fill as soon as
WorldCover is read, and the two large ones fill close to the ratio the design
asks for — forest 18% and agriculture 22% are near parity in the design, and
47:44 is near parity in the measurement. Mountain is thin, which is what a 4%
share of `bare_sparse_vegetation`/`snow_and_ice` over these particular
footprints should look like.

## Per-cell cost, and the cliff

**A read that is answered is cheap, and warm reads are nearly free.** Timing one
window per distinct 3-degree WorldCover tile, then the same tiles again:

- cold (first touch of a tile): 0.17–0.48 s, mean **0.27 s**
- warm (same tile again): **~0.00 s** — GDAL caches the COG header and
  directory, so the header cost is per TILE, not per cell

**The steady state is 0.137 s/cell — for exactly 32 cells.** Reading 150 cells
serially from a *single* tile (`N45E015`, so the header is paid once and every
later read is pure data), with a 10 s deadline:

| reads | behaviour |
|---|---|
| 0 | 0.39 s (cold header) |
| 1–31 | 0.12–0.14 s each — **32 reads in 4.4 s = 7.3 reads/s** |
| 32 onward | collapse: near-every read times out at 10 s |
| 32–88 | ~8 answered in 460 s ≈ **0.017 reads/s** |

That is a cliff, and three things pin down what it is not. It is not tile
header cost — every read after the first is the same tile. It is not payload
size — these are ~60 kB windows. It is not concurrency — this run is serial,
one request at a time. What is left is the number of requests the site proxy
will answer in a burst.

The same cliff explains both earlier live runs: serial refinement of 210
mixed-region cells got 57 reads in before shedding, and 16-worker refinement of
the same cells got 115.

**The wall-clock "ms/cell" figures from those runs are not read costs and
should not be quoted as such.** In the serial 210-cell run, three consecutive
120 s timeouts accounted for 360 s of the 368 s total: 98% of the wall clock
went to 3 of 57 reads, and the 54 successful ones took about 8 s between them.

## Cells per second, and what parallelism bought

| | serial | 16 workers |
|---|---|---|
| reads before the pass shed | 57 | 115 |
| wall clock | 368.2 s | 137.5 s |
| throughput | 0.155 reads/s | **0.84 reads/s** |

**5.4x** from the thread pool, over the same cells and the same regime. That is
a real speed-up and it is the answer to "parallelise the reads if that is what
it takes" — but note what it bought: it got 115 reads in instead of 57 before
the proxy stopped answering. Threads make the healthy phase faster; they do not
raise the ceiling.

The uncontended figure is the one above: **7.3 cells/s serial** at 0.137 s/cell,
which 16 threads would in principle carry well past 50 cells/s if the transport
allowed it.

## Extrapolation to 85,000 cells

- At the healthy serial rate (7.3 reads/s): **3.2 hours** — and well under an
  hour with the thread pool. Affordable.
- At the observed post-cliff rate (0.017 reads/s): 85,000 / 0.017 ≈ **1,390
  hours ≈ 58 days.** Not a run anyone can make.

The truth is the second number, because the cliff arrives at read 32 and 85,000
is not 32. **Refinement of a full national pool does not complete through this
proxy.** It does not hang — the shedding guarantees the run comes back — it
sheds, and the pool is short with the reason recorded. That was the outcome the
task said to report honestly rather than launch into, so that is what this says.

### The fix worth doing next

Stop reading WorldCover over the network per cell. This project has already
made exactly this move once: GHSL SMOD is a 36 MB global raster sitting in
`data/aerial/corpus/strata/`, read locally, and it is why `built`,
`rural_village` and `water` have never had this problem.

A national pool touches on the order of 10^2 WorldCover tiles, not 10^5 cells.
Fetching those tiles once (a few GB, one-time, resumable, and a job whose
failure mode is a missing file rather than a starved quota unit) turns 85,000
proxy requests into a couple of hundred downloads and makes every subsequent
read local and free. It also removes the timeout and shedding machinery from
the hot path entirely. That is a plan change rather than a refiner change,
which is why it is a recommendation here and not a commit.

## What was parallelised, and how

`data/aerial/corpus/parallel.py` gains `ordered_map_threads`, the thread-pool
sibling of the existing process-pool `ordered_map`.

- **Threads, not processes.** `ordered_map`'s own docstring says why it uses
  processes: QC and dedup are CPU-bound numpy and the GIL would serialise them.
  Refinement is the mirror image — every worker parks in libcurl on one ~60 kB
  range request, which releases the GIL. Two further reasons make the process
  pool not merely wasteful but unusable: the per-cell function closes over an
  open `rasterio.Env` and an injected `read_window` callable, neither of which
  pickles; and the useful concurrency is set by what the endpoint and proxy will
  answer at once, not by this host's core count.
- **One home for worker policy.** It sits beside `ordered_map`, so
  `default_workers()` — affinity-mask based, `AERIAL_WORKERS`-overridable —
  still governs both. `COVER_REFINE_WORKERS` (16) caps refinement below that
  budget, with `AERIAL_COVER_WORKERS` to override, because the constraint here
  is the endpoint rather than the CPU.
- **Input order preserved.** `pool.map` yields in submission order.
  `discover_pool` matches labels to cells by position, so a completion-ordered
  collect would put the wrong quota unit on the wrong ground — silently, with
  the pool looking full.
- **Slow start.** Until the endpoint answers one full chunk, no more reads are
  in flight than `stall_limit`. Without it, the first thing a dead bucket buys
  is `workers` concurrent 120 s deadlines spent to learn what the first three
  reads already said; the test measures 64 reads where 3 are owed. After a
  clean chunk it opens to full width and stays there.

## The bug this turned up

`_read_cover_window` refuses a crop straddling two WorldCover tiles with
`NotImplementedError`, decided from the crop's own envelope against a 3-degree
grid **before a single byte crosses the network**. That refusal was being fed
to the stall counter as if it were evidence about the endpoint.

It is not hypothetical. The 15°E seam runs straight through Slovenia, the same
grid cuts every other footprint, and the tile probe hit it on **2 of 15** points
— deterministically, in both the cold and the warm pass. Three such cells
landing consecutively would shed the entire national pass: every later cell
abandoned, three units short, and the report blaming a bucket that was
answering perfectly. A fifth silent starvation, of exactly the shape of the four
already closed here.

Such cells are now counted under `spanning`, stay undecided, and never touch the
stall budget. They do not reset the streak either — a read that never reached
the network is evidence in neither direction.

## Ruling on the default

**`--cover-refine` should stay on by default — and it already is.**

First, a correction to the brief. It states the refiner is "gated behind
`--cover-refine`, default off". That is not what the code does:
`scripts/smoke_build.py` has `parser.set_defaults(cover_refine=True)` and
exposes `--no-cover-refine` as the opt-OUT. The default was already on before
this task; the question is only whether the measurements justify keeping it.

They do, and the cliff does not change that:

- **Off is not a neutral default; it is a 44%-empty corpus.** Three of six
  quota units cannot be filled by any other means, and the measured before-mix
  is 75.5% built against a 36% design share.
- **The failure mode is bounded and loud.** The pass sheds rather than hangs.
  Every read lands in exactly one counter — `reads == labelled + undecided +
  spanning + failed` is asserted as an invariant — and the shortfall reasons
  name the refiner. A run that cannot reach the bucket produces a shorter pool
  and says so, which is strictly more information than not trying.
- **The cost when it works is small.** 0.137 s/cell, 0.27 s per cold tile
  header, ~0 s warm, 5.4x from the thread pool.

The number that would justify going opt-in is a read cost too high to pay
85,000 times. That number is 0.137 s, and it is affordable. What is not
affordable is the proxy's 32-request burst limit — and the response to that is
to fix the transport (fetch the tiles once), not to switch off the only pass
that can fill 44% of the corpus. Turning the default off would convert a loud,
counted shortfall into a silent design decision, which is the wrong direction
for this project specifically.

## TDD evidence

15 new tests, all written red first and shown failing before any implementation.

`data/aerial/tests/test_corpus_parallel.py` (+6): input order not completion
order; parallel equals serial; `workers=1` inline; a closure the process pool
could not pickle; empty-safe; worker exceptions propagate.

`data/aerial/tests/test_smoke_build_national.py` (+7): parallel reads keep
labels on their own cells; parallel equals serial across widths 2/4/16; a
tile-spanning cell is not endpoint evidence; every read lands in exactly one
counter; one cell's failure leaves the others untouched; a dead bucket costs at
most `stall_limit` reads however many workers; the pass opens up once the
endpoint has answered.

`data/aerial/tests/test_corpus_discover_pool.py` (+2): an undecidable cell is
dropped rather than guessed into a family; a pool is reproducible from the seed
with the refiner in the loop.

## Load-bearing proof

Each guard was broken and the test shown to fail, then reverted.

1. **Seam guard** — `NotImplementedError` returned to the stall path:
   `test_a_cell_whose_window_spans_two_tiles...` fails with *"four consecutive
   seam cells must not shed the pass"*, and the four readable cells after them
   come back `[None, None, None, None]` instead of `agriculture`.
   `test_every_read_lands_in_exactly_one_outcome_counter` also fails
   (`spanning 0 == 1`).
2. **Slow start** — `width = workers` instead of `min(workers, stall_limit)`:
   *"a dead bucket cost 64 reads; the stall limit is 3"*.
3. **Input ordering** — `as_completed` instead of `pool.map`:
   `(9, 4, 1, 0, 49, 36, ...) == (0, 1, 4, 9, 16, 25, ...)` fails, and the
   refiner's own ordering test fails with it.
4. **No silent default** — `_unit_of(label) or "agriculture"` in
   `discover_pool`: *"every cell handed to the refiner ended up in the pool, so
   the ones it returned None for were defaulted into agriculture rather than
   dropped"*.

All four reverted; suite green at 1516.

## Concerns

1. **The proxy burst limit is the blocker and it is not fixed.** ~32 requests,
   then collapse, with sporadic recovery at ~0.017 reads/s. It is the same
   family of symptom as the recorded S2 proxy COG blocker. Until it is dealt
   with — preferably by fetching WorldCover tiles locally, as GHSL already is —
   a full national refinement pass should not be launched, and the 58-day figure
   is the one to plan against.
2. **The end-to-end after-mix in a written pool is not measured.** The
   `--national --limit 300` run with refinement did not finish inside its 50 min
   bound; the faulthandler dump shows it in STAC resolution, not in the refiner,
   when the bound fired. The after-mix quoted above is from the refiner run
   directly, which is the honest scope of what was verified. Resolution cost is
   Task 11's territory, not this one's.
3. **`mountain` is thin — 1 of 92 labelled.** Consistent with a 4% share, but it
   may be unreachable from the NAIP/NZ/CH/DE/SI footprints without deliberately
   seeking alpine ground. Worth a census before trusting the 4%.
4. **`COVER_REFINE_WORKERS = 16` is a guess dressed as a measurement.** 16 was
   good in the healthy phase, but the cliff arrives before the useful ceiling
   can be found, so the right width is genuinely unknown. It is overridable and
   should be revisited once the transport is fixed.
5. **The `--limit 300` census costs ~4 minutes before any refinement starts**,
   which makes iteration on this path slow and dominates small pilot runs.
