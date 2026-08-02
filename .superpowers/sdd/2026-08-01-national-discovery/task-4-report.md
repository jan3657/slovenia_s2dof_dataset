# Task 4 report — candidate cells enumerated from a real footprint

**Branch:** `worktree-agent-a5ec230ba361c78db`
(worktree `/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset/.claude/worktrees/agent-a5ec230ba361c78db`)

**Status:** DONE

**Commits:**

- `7793bfe` discovery: enumerate candidate cells from the ground, not from a human's boxes
- `6087eb3` discovery: pin the covering range against the reference reprojection
- (this report)

**Suite:** `python -m pytest data/aerial -q` → **1409 passed, 3 skipped**
(baseline 1395 collected + 17 new; nothing pre-existing touched).

---

## What I implemented

`data/aerial/corpus/footprint_index.py`, carrying the two interfaces Task 5
consumes under exactly the agreed names:

- **`CellRef`** — frozen dataclass `(crs, col, row, bbox)`. `col`/`row` are
  `lattice.Cell.ix`/`iy` under the names `Strata.classify_cell` and the sampler
  use. `bbox` is `lattice.cell_bbox` of exactly those indices, carried rather
  than recomputed so a consumer never needs to know the cell size to know the
  ground. One convenience method, `CellRef.cell() -> lattice.Cell`, for
  `cell_id` / `crop_id` / `spatial_cell_id_for`; it adds no field, so the field
  tuple and equality are exactly as specified.
- **`candidate_cells(footprint_wgs84, crs, seed, limit, *, draw_budget=None)
  -> tuple[CellRef, ...]`**, deterministic under `seed`. All four of the brief's
  arguments are positional, so Task 5 may call it either way.

Three supporting names are public because Tasks 5 and 8 will want them for
*reporting*, not for control flow:

- `project_footprint(footprint_wgs84, crs)` — densify, then project.
- `covering_index_range(footprint_wgs84, crs) -> (col0, row0, col1, row1)`,
  upper bounds exclusive. Four integers, never the cells themselves.
- `default_draw_budget(limit, covering_cells)`.

Constants: `FOOTPRINT_CRS = "EPSG:4326"`, `DENSIFY_DEG = 0.05`,
`DRAWS_PER_CELL = 64`, `MIN_DRAW_BUDGET = 1024`.

Everything refused raises `FootprintIndexError(ValueError)`: negative `limit`,
a `draw_budget` below 1, an empty footprint, a footprint whose bounds are not
lon/lat, a CRS name the lattice would refuse, and a footprint that does not
project finitely into the given CRS.

## How `lattice.py` was reused, and the friction

**`lattice.py` composed cleanly and no second lattice was written.** It is not
tile-scoped, which was the risk flagged in the brief: `Cell` is an open-ended
`(crs, size_m, ix, iy)` on a grid snapped to the CRS origin, and
`cell_for_point`, `cell_bbox` and `cell_centre` are pure arithmetic over it. An
open-ended national grid is exactly what it already is.

- **Index range** comes from `cell_for_point(crs, xmin, ymin, CROP_SIZE_M)` and
  the same at `(xmax, ymax)`, `+1` on the upper pair. `cell_for_point` floors
  toward negative infinity, which matters for EPSG:3794's small northings and
  for any CRS running negative — a hand-rolled `int()` would have overlapped
  cells across the origin.
- **Every returned bbox is `cell_bbox(Cell(crs, CROP_SIZE_M, col, row))`**, not
  local arithmetic. Non-overlap is therefore *inherited*, not re-derived: two
  distinct `(col, row)` pairs on an origin-snapped grid cannot overlap, which is
  parent §4's invariant. Dedup of drawn cells is a `set` of `(col, row)`.
- **CRS validation is delegated.** `_validate_crs` constructs a throwaway `Cell`
  and translates `LatticeError` into `FootprintIndexError`, so this module
  cannot admit a CRS name that `cell_id` would later refuse.

**The friction, and the only place lattice is not called directly.** The
acceptance test needs a cell centre per *draw*, and there are millions of draws.
Calling `cell_centre` once per draw means a Python-level call per
point-in-polygon test, which is the difference between seconds and minutes at
national scale. Centres are therefore computed vectorised in numpy —
`col * CROP_SIZE_M + CROP_SIZE_M / 2`, which is `cell_centre`'s body, two lines
of duplicated lattice arithmetic.

That duplication is pinned back to the original by test rather than left on
trust: `test_every_accepted_cell_has_its_centre_on_the_footprint` recomputes the
centre of every accepted cell with `lattice.cell_centre` and asserts it lands on
an *independently projected* copy of the footprint, and
`test_cells_are_minted_by_the_shared_lattice` asserts every bbox equals
`lattice.cell_bbox` of the same indices. If the vectorised copy ever drifts from
the lattice, both fail.

Second, smaller friction: `_transformer` is an `lru_cache`d
`pyproj.Transformer`, mirroring `dedup._transformer` exactly (same cache, same
rationale — `rasterio.warp.transform_bounds` rebuilds its transformer per call
at ~15 ms). See concern 2.

## The draw budget, and what happens when it is exhausted

**Nothing materialises the covering range.** Index pairs are drawn from the
*flat* range — `rng.randrange(n_cols * n_rows)`, then `divmod` into
`(col, row)`. `total` is a number, never a list. A cell is accepted when its
centre falls on the projected footprint and it has not already been drawn.

Draws are evaluated in batches of 4,096 through `shapely.contains_xy` against a
`shapely.prepare`d footprint. Batching changes only how the result is computed,
never the result: the RNG is consumed strictly in order and the returned tuple
is in draw order.

**Default budget: `max(1024, 64 * min(limit, covering_cells))`.** Bounded by the
*smaller* of what was asked for and what exists, so a limit of 5,000 over a
footprint holding nine cells does not buy itself 320,000 draws to rediscover the
same nine. 64 draws per cell is deliberately generous: a footprint covering a
sixteenth of its own bounding box still fills its limit, and a wasted draw costs
one lane of a vectorised point-in-polygon test.

**When the budget is exhausted, `candidate_cells` returns short. It does not
raise, and it does not loop.** A footprint that is mostly ocean terminates at
its budget with however many cells it found. A caller that asked for 85,000 and
received 38,745 has *measured* a supply shortfall — precisely what design D4
wants reported instead of spun against — and Task 5's cap-and-redistribute reads
that signal as `len(cells) < limit`. A caller wanting to distinguish "thin
footprint" from "budget too tight" can pass `draw_budget` explicitly or
recompute `default_draw_budget` itself.

## Measured behaviour over large footprints

Real projected footprints, `random.Random(seed)`, peak traced memory of the
whole call:

| footprint | crs | covering range | limit | returned | budget | time | peak mem |
|---|---|---|---|---|---|---|---|
| Slovenia bbox | 3794 | 40,089 | 1,000 | 1,000 | 64,000 | 0.03 s | 0.7 MB |
| Slovenia bbox | 3794 | 40,089 | 85,000 | **38,745** | 2,565,696 | 11.2 s | 16.7 MB |
| CONUS bbox (NAIP) | 5070 | 17,674,750 | 1,000 | 1,000 | 64,000 | 0.10 s | 0.9 MB |
| CONUS bbox (NAIP) | 5070 | 17,674,750 | 85,000 | 85,000 | 5,440,000 | 2.55 s | 38.7 MB |
| NZ bbox (mostly ocean) | 2193 | 1,746,912 | 1,000 | 1,000 | 64,000 | 0.07 s | 0.7 MB |
| NZ bbox (mostly ocean) | 2193 | 1,746,912 | 85,000 | 85,000 | 5,440,000 | 2.51 s | 38.8 MB |

**Filling 1,000 cells over a country-sized box takes roughly 1,100–1,700 draws
and 0.03–0.10 s.** The draw count is the limit divided by the acceptance rate:
Slovenia's outline fills about 97% of its own bounding box after projection, so
~1,030 draws; the CONUS box projected into Albers is a curved trapezoid filling
about 60% of its bounds, so ~1,700. Neither number depends on the size of the
range — the 17.7-million-cell CONUS range and the 40-thousand-cell Slovenia
range both fill 1,000 cells in a tenth of a second and under a megabyte. That is
the "never materialised" property, measured rather than asserted.

Other readings:

- **85,000 cells from a 17.7-million-cell range: 2.5 s, 39 MB.** This is the
  pilot's shape. Memory is the accepted cells plus one 4,096-draw batch.
- **The short row is the important one.** Slovenia's bbox holds ~38,750 cells
  whose centres are on the footprint. Asked for 85,000 it returned 38,745 after
  exhausting 2.57 M draws in 11.2 s, and stopped. That is the no-spin guarantee
  under the worst realistic input, and 11.2 s is the ceiling of that behaviour
  for a limit set well above a national supply.
- **NZ's bbox is largely ocean and still fills 85,000 in 2.5 s**, because 64
  draws per cell absorbs the rejection rate.

The projection itself was checked against this codebase's reference
reprojection. `project_footprint` densifies at 0.05° (~5 km) where
`rasterio.warp.transform_bounds` densifies 21 points to an edge: on Slovenia's
bbox the two agree to 0.06 m, and on the 59°-wide CONUS box ours comes out 134 m
*wider* on the curved southern edge. Wider is the safe direction — a range may
include ground the footprint lacks, since every drawn cell is still centre
tested, but it must never exclude ground the footprint has, which would be a
silent loss of supply with no symptom.
`test_the_covering_range_never_excludes_ground_the_reference_projection_finds`
pins that direction.

## TDD evidence

**RED** — the test file written first, implementation absent:

```
$ python -m pytest data/aerial/tests/test_corpus_footprint_index.py -q
ImportError while importing test module '.../test_corpus_footprint_index.py'.
data/aerial/tests/test_corpus_footprint_index.py:17: in <module>
    from data.aerial.corpus.footprint_index import (
E   ModuleNotFoundError: No module named 'data.aerial.corpus.footprint_index'
=========================== short test summary info ============================
ERROR data/aerial/tests/test_corpus_footprint_index.py
1 error in 0.79s
```

**GREEN** — after `footprint_index.py`:

```
$ python -m pytest data/aerial/tests/test_corpus_footprint_index.py -q
.................                                                        [100%]
17 passed in 0.54s
```

**FULL SUITE** — `python -m pytest data/aerial -q`:

```
$ python -m pytest data/aerial -q
1409 passed, 3 skipped, 17 warnings in 611.36s (0:10:11)
```

Reconciled against the stated baseline of 1395: `--collect-only` reports 1412
collected, of which 17 are this task's, leaving 1395. The baseline figure was
therefore the *collected* count — this environment splits it 1392 passed + 3
skipped. The 3 skips are pre-existing, in `test_corpus_boundaries.py` and
`test_corpus_label_scene.py`, and need fixtures unrelated to this task. No
existing test was weakened, skipped or deleted; all 17 new tests are additive.

**A brief test that was weaker than it looked.** The brief's
`test_enumeration_is_deterministic_under_seed` uses a footprint holding 36 cells
against a limit of 40. Measured: seeds 7 and 8 return the *same set* in a
different order, so the brief's `!= a` would pass even for an implementation
whose seed merely shuffled a fixed selection. The test is kept exactly as
written — it does pin the draw-order contract, which is real, because the
sampler fills quota units in the order it is handed cells — and
`test_the_seed_changes_which_cells_are_drawn_not_only_their_order` was added
beside it on a footprint that is genuinely sampled (40,089 cells available, 40
asked for), asserting the two seeds choose different ground.

## Files changed

- `data/aerial/corpus/footprint_index.py` — new
- `data/aerial/tests/test_corpus_footprint_index.py` — new, 17 tests
- `.superpowers/sdd/2026-08-01-national-discovery/task-4-report.md` — this file

No existing file was modified. Everything staged by path; `git add -A` never
used.

## Self-review findings

Changed or added after re-reading with fresh eyes:

1. **The brief's seed test was insufficient** (above). Fixed by adding a test,
   never by weakening the original.
2. **An already-projected footprint was accepted silently.** Passing EPSG:3794
   metres where lon/lat was expected produced a finite but nonsensical
   projection and a plausible-looking tuple of cells for ground nobody
   surveyed. Now refused with a named error and a test. This is a realistic
   mistake for a caller assembling footprints from route catalogues that publish
   in their native CRS.
3. **The default budget originally ignored the supply.** `64 * limit` meant a
   limit of 5,000 over nine cells of ground bought 320,000 pointless draws. Now
   `64 * min(limit, covering_cells)`.
4. **Agreement with `transform_bounds` was unverified.** Measured, found ours is
   the wider side, and pinned that direction with a test so a later
   "simplification" of the densification cannot narrow the range unnoticed.
   (This is commit `6087eb3`, which was the uncommitted work at the interrupt —
   deliberate, kept, not an abandoned experiment.)
5. Checked for a name collision with the existing
   `data/aerial/tests/test_footprint.py` — unrelated; no `footprint_index` or
   `candidate_cells` exists anywhere else in the tree.
6. Confirmed no test can reach the network: `pyproj.network.is_network_enabled()`
   is `False` here, so no datum grid is fetched, and every test geometry is an
   inline `shapely.box`. Nothing is downloaded and nothing is read from disk.

## Concerns

1. **Centre-in-footprint admits edge-straddling cells.** The brief specifies the
   cell *centre* as the acceptance test and that is what is implemented. A cell
   whose centre is inside but whose square crosses the footprint edge yields a
   crop with a source border, which parent §9 rejects. That rejection happens
   downstream in ingest (valid-fraction / `crop_cells_covered`), so nothing
   ships wrongly — but a small, systematic fraction of drawn candidates will be
   rejected at fetch time along every footprint boundary, and fetching them
   costs requests. Task 8's measurement should quantify it. If it is material,
   the fix is a containment predicate on the cell bbox instead of the centre: a
   two-line change here and a supply reduction there, worth deciding with the
   number in hand.
2. **`_transformer` is `lru_cache`d, and pyproj `Transformer` objects should not
   be shared across threads.** Same pattern `dedup._transformer` already uses,
   so not a new risk — but if Task 5 ever calls `candidate_cells` from
   `corpus/parallel.py` worker *threads*, the cache must become thread-local.
   Processes are fine.
3. **11 s is the worst case when a limit far exceeds the supply.** Bounded and
   correct, but if Task 5 calls `candidate_cells` per block per iteration
   against an unreduced target, that cost multiplies. Task 5 Step 1 (census
   first, reduce the target to measured supply) avoids it entirely — one more
   reason that pre-check must stay load-bearing.
4. **`DRAWS_PER_CELL = 64` is a chosen number, not a derived one.** It sits
   comfortably above the coupon-collector requirement (`ln N` ≈ 10.6 at
   N = 40,000) and above any realistic footprint-to-bbox rejection rate, but it
   is a tunable Task 8 should record alongside the built-threshold parameter
   rather than leave implicit.
