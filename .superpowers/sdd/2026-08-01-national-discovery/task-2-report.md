# Task 2 report: classify a ground cell into a quota family

Branch: `worktree-agent-a47c9e93acbac2e34`

## What I implemented

`data/aerial/corpus/strata.py`:

- `QUOTA_FAMILIES = ("built", "agriculture", "forest", "rural_village", "water", "mountain")`
- `BUILT_FRACTION_THRESHOLD = 0.10`, `NODATA_BUILT = 4294967295`, `NODATA_SMOD = -200`,
  `SMOD_RURAL_CLUSTER = 13`, `SMOD_WATER = 10`
- `family_codes(built, smod, cell_area_m2=1e6) -> np.int8[...]` — **the rule, once**, in the
  spec's D2 order: built fraction ≥ threshold, then SMOD 13, then SMOD 10, else undecided
  (`-1`). Vectorised, so the point lookup and the census cannot drift apart.
- `class Strata` (frozen dataclass) with `load(built_s, smod)`, `classify_cell(col, row)`,
  `classify(lon, lat)`, `cell_of(lon, lat)`, `shape`, `cell_area_km2`.
- `load_strata()` — the Task 1 wiring: `Strata.load(*strata_paths())`, imported lazily so the
  corpus package does not take `scripts/` as a dependency at module scope.
- `census(strata, geom_wgs84) -> dict[str, int]` — km² per family, by cell centre.
- `StrataError` base, with `MissingStrataLayerError`, `MisalignedStrataError`,
  `SwappedStrataPairError`.

The classification order is unchanged from the brief and the rationale (aerial crops show
*form*; 48.1% of SMOD-built cells are under 5% built by surface) is recorded in the module
header so a future reader cannot "tidy" the order without reading why.

## TDD evidence

RED — `python -m pytest data/aerial/tests/test_corpus_strata.py -q`, before `strata.py` existed:

```
>       from data.aerial.corpus.strata import Strata, census
E       ImportError: cannot import name 'Strata' from 'data.aerial.corpus.strata' (unknown location)
...
14 failed in 9.88s
```

Committed at that point as `fc2574f strata: failing test for cell classification (RED)`.

GREEN — same command after the implementation (18 tests at that point; 20 after self-review):

```
..................                                                       [100%]
18 passed in 2.56s
```

```
....................                                                     [100%]
20 passed in 1.48s
```

Full suite — `python -m pytest data/aerial -q`, on the final tree:

```
1417 passed, 3 skipped, 18 warnings in 375.42s (0:06:15)
```

The 3 skips are the pre-existing boundary tests that need a gitignored derived layer.

**A correction to the briefed baseline.** The brief says a fresh worktree is 1395 passed / 3
skipped; this worktree collects 1400 tests without my file and 1420 with it, so the
pre-existing baseline here is **1397 passed / 3 skipped**, and 1397 + 20 = 1417. Measured:

```
$ python -m pytest data/aerial --collect-only -q | tail -2
1420 tests collected
$ python -m pytest data/aerial --collect-only -q --ignore=data/aerial/tests/test_corpus_strata.py | tail -2
1400 tests collected
```

Nothing failed either way; flagging it only so the next agent does not chase a 2-test gap.

No test touches the network and no test opens the real rasters: every fixture is a synthetic
raster written to `tmp_path`, the largest being 20×20 cells (400 of the real grid's 650 M).

## How `Strata.load` asserts the two rasters are cell-aligned

It opens both, takes `(width, height, str(crs), tuple(transform)[:6])` from each header and
compares the four field by field. On any difference it raises `MisalignedStrataError` naming
**which** field moved and its value in each file — a misaligned pair does not mis-stratify
*some* cells, it mis-stratifies *every* cell, silently and plausibly, so the message has to
say what to look at. The comparison is exact, matching `fetch_strata_layers.assert_expected_grid`;
the controller verified the two real transforms are byte-identical, so a tolerance would only
be a way to accept something that should stop the run.

The check is cheap header metadata, so it is made on every load rather than trusted from the
lockfile — the lockfile proves what was *downloaded*, not what is being *passed in*.

**One thing alignment provably cannot catch, so I added a second check.** The two rasters are
the same grid, therefore passing them in the wrong order is perfectly aligned: it loads clean
and classifies every cell on Earth as undecided (m² read as a class code is never 13 or 10; a
class code read as m² is never 10% of a km²). That is a silent, total, plausible-looking
failure — an empty national pool with no error anywhere. `_assert_roles` refuses it on dtype
(BUILT-S unsigned, SMOD signed), which is free and comes from the header, and
`SwappedStrataPairError` says both "the arguments may be the wrong way round" and "or the JRC
products changed and the rule needs rereading". `load_strata()` exists for the same reason: one
place where `strata_paths()`'s order meets `Strata.load`'s.

## The WGS84 → Mollweide transform

`cell_of(lon, lat)` transforms with `pyproj.Transformer.from_crs("EPSG:4326", str(self.crs),
always_xy=True)` and then applies `~transform * (x, y)` with `floor`.

- **Target CRS comes from the loaded raster**, not from a hardcoded `ESRI:54009`. The CRS the
  cells are actually in is the only one the inverse affine is valid for.
- **`always_xy=True`** so the argument order is lon, lat. A swapped lon/lat is the classic bug
  here and it is silent, so it has a dedicated assertion:
  `test_classify_takes_wgs84_lon_lat_in_that_order` anchors lon 0 / lat 0 on the grid origin
  (transform-library independent: Mollweide puts null island at x=0, y=0), checks a second
  point against an independently constructed transformer, and asserts the swapped call does
  **not** agree.
- **Non-finite results are `None`**, not an exception and not a garbage index: PROJ returns
  `inf` for a latitude outside the domain and `nan` for `nan`.
- **Out-of-grid is `None`, never a wrapped index.** Both `cell_of` and `classify_cell` bounds
  check, including negatives — a `-1` index would quietly answer with the far side of the world.

I verified the arithmetic against the real grid in the committed `SOURCES.lock.json`
(`36082×18000`, origin `-18041000, 9000000`, 1000 m, identical in both layers) without opening
a raster: Ljubljana lands at cell (19198, 3545), null island at (18041, 9000), Sydney at
(31544, 13093), Anchorage at (8547, 2009) — all in range, in the right quadrants.

For `census` the geometry is **segmentized to 0.02° (~2 km) before reprojection**. Mollweide's
meridians are curves; a country bbox reprojected corner to corner would cut across them and
lose or gain cells along the edge. 0.02° is a fraction of the 1 km cell the result is counted in.

## Deviation from the brief, and why

The brief says `load` "reads both into memory (18 MB + 146 MB is fine on this host)". Those are
the **compressed GeoTIFF** sizes. Decoded, 36082×18000 is 2.6 GB of uint32 plus 1.3 GB of
int16 — **3.9 GB resident**, held for the whole discovery run.

So `load` applies the rule strip by strip (512 rows, ~111 MB per read) and keeps only the
result: one int8 family code per cell, **650 MB**. Same answers, a sixth of the memory, and the
point lookup becomes a pure array index. Every interface in the brief is unchanged.

What this costs: `Strata` no longer holds the built-up *magnitude*, so a later task that wants
to rank cells *within* the built family by how built they are must reopen the raster — a
windowed read over one country, not a global array kept alive for the run. Say the word and I
will keep the raw pair instead.

Because every other fixture fits in one strip, the strip seam has its own test
(`test_a_grid_read_in_strips_classifies_the_same_as_one_read`, `strip_rows=2` over 7 rows
vs. one read).

## Self-review findings (things I found and fixed after GREEN)

1. **`Transformer.from_crs` is 5.8 ms; the transform it produces is 0.001 ms** (measured on
   this host). My first version built it in a plain `@property`, i.e. once per lookup: 500 000
   candidate cells would have spent **48 minutes in PROJ initialisation** for 0.5 s of
   arithmetic — precisely the cost this module exists to remove. Now a `cached_property`
   (which writes through `__dict__`, so it works on a frozen dataclass), with the measurement
   in the docstring and a test that it is built once.
2. **The swapped-pair hole** described above. Found by asking what the alignment check *cannot*
   see; now `SwappedStrataPairError` plus a test.
3. **The strip seam was untested** — every fixture is ≤ 8 rows. Added the equivalence test.
4. `@dataclass(frozen=True, eq=False)`: the generated `__eq__`/`__hash__` over numpy arrays
   would raise "truth value is ambiguous" if anything ever compared two `Strata`.
5. Dropped an early `_cell_area_m2_of(array)` helper that ignored its argument and returned a
   constant; the cell area now comes from the transform (`abs(a*e)`), so the fraction
   denominator and `cell_area_km2` cannot disagree.
6. `built.astype(np.float64)` before dividing — integer division of uint32 m² would floor every
   fraction to 0 and nothing would ever be built.
7. **Antimeridian footprints.** New Zealand is a Wave A source and the Chathams sit past 180.
   Measured: `box(179, -44, 181, -43)` reprojects to x = −14 848 km .. +14 850 km — the whole
   world backwards — so `census` would have returned a quietly wrong number for exactly one
   source. It now refuses a WGS84 geometry whose longitudes leave [−180, 180] and tells the
   caller to split it and add the two censuses. The other convention (a MultiPolygon already
   split at 180) was correct and is untouched.
8. **An empty geometry crashed `census`.** `.bounds` is `()` on an empty geometry, so the
   antimeridian guard's unpack raised "not enough values to unpack" at the one place a caller
   most plausibly produces one — a footprint intersected with a region that did not overlap.
   Now zero, like any other geometry containing no cell centres.
9. Every geographic assertion originally sat at lon 0 / lat 0, where a sign slip is invisible.
   Added `test_a_window_of_the_real_grid_puts_ljubljana_in_the_right_cell`: a 20×20 sub-window
   of the real grid (real origin arithmetic, real pixel, 400 cells) on which Ljubljana must
   land at local cell (8, 5), matching the global (19198, 3545) predicted from the lockfile.

## Concerns

1. **`census` omits undecided area by design.** The returned dict has exactly the six family
   keys, zeros included. Undecided cells are not a family and are not a key — their area is
   "geometry area minus this sum", a subtraction a caller makes on purpose. If the controller
   wants the undecided total surfaced (it is the size of Task 5's job), say so and I will add
   a separate accessor rather than a seventh key that would silently join the quota loop.
2. **NoData in *either* raster defers the cell** (`test_one_nodata_raster_is_enough_to_defer_the_cell`).
   Rationale: without BUILT-S the leading rule cannot be evaluated, and no fallback family may
   be awarded without knowing the rule that outranks it did not fire. **The risk this creates:**
   if GHS-BUILT-S carries NoData over ocean (I could not check — the rasters are gitignored and
   absent here), then coastal/ocean cells that SMOD calls water (class 10) would come back
   `None` instead of `"water"`, and the `water` family would under-count. Inland lakes, which
   sit inside the BUILT-S land mask, are unaffected. This is one `known` expression in
   `family_codes` and is the first thing to check when the first national census is run — if
   `water` looks short, that is why.
3. **Module/directory name collision.** `data/aerial/corpus/strata.py` (this module) and
   `data/aerial/corpus/strata/` (Task 1's raster directory) share a name. CPython resolves the
   regular module ahead of the namespace-package directory, deterministically, and all 1413
   tests pass — but the RED failure printed `ImportError ... (unknown location)`, which is the
   namespace-package shape, and that is exactly how this would look if `strata.py` were ever
   mis-packaged or shadowed. Both names came from the plan, so I did not rename either;
   flagging it because the failure mode is confusing rather than loud.
4. `census` is O(rows × cols) over the geometry's bounding window with a prepared-geometry
   point test per row. Correct and fast for a country; a whole-globe geometry would be 650 M
   point tests. If a caller ever passes a global footprint, that wants a different algorithm.
5. **`census` raises `ValueError`, not a `StrataError`, for an antimeridian footprint.** That
   is a bad argument rather than a bad layer, so it is a plain `ValueError` — a caller
   catching `StrataError` will not catch it. Say the word if you would rather it were in the
   family.

## Files changed

- `data/aerial/corpus/strata.py` (new, ~390 lines)
- `data/aerial/tests/test_corpus_strata.py` (new, 20 tests)
- `.superpowers/sdd/2026-08-01-national-discovery/task-2-report.md` (this file)
