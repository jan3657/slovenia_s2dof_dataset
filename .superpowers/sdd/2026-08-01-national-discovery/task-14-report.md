# Task 14 report: the WorldCover tile mirror

Branch `worktree-agent-a73d6ffc8d81f2cc6`.

Full suite with the mirror present: **1564 passed** (baseline 1530 + 34 new),
589 s. Nothing skipped, nothing deleted, nothing weakened.

## How the tile list is derived

`scripts/fetch_worldcover_tiles.py:tiles_for_footprints` takes the WGS84
footprints of every release-ready product and returns the WorldCover 3 degree
tiles a drawn crop on any of them can be read from. The footprints come from
`smoke_build.national_plans` - the *same* geometry `--national` draws over, not
a second copy - so a product added, re-filtered, or split per UTM zone changes
the mirror with no edit in the fetcher.

Two details are load-bearing:

**Padding.** The footprint is buffered by `TILE_PAD_DEG = 0.02` (~2.2 km)
before tiles are selected. `footprint_index.candidate_cells` accepts a cell on
its **centre** falling inside the footprint, and a crop is 1024 m wide, so half
a crop hangs outside; `read_cover_window` then pads the window by two more
pixels. Without the buffer, a footprint that merely comes *near* a 3 degree
seam has crops on the far side of it that the mirror would not hold, and every
one of them would fall back to the remote path this task exists to stop using.
`test_a_footprint_stopping_JUST_short_of_a_seam_still_takes_the_next_tile`
pins it.

**Intersection, not bounding box.** A tile is taken when the padded footprint
*intersects* it. NAIP's ten per-zone clips and New Zealand's two islands have
bounding boxes full of ocean; a box-derived list would mirror tens of
gigabytes of it.

## The seam

Two different seam cases, both covered.

*Deriving the list.* A footprint on a seam needs both tiles, and on a corner
all four - `test_a_footprint_straddling_a_tile_seam_needs_BOTH_tiles` and
`test_a_footprint_over_a_tile_CORNER_needs_all_four`. Negative longitudes and
latitudes floor **down**, so the tile holding (-0.5, -0.5) is `S03W003`; a tile
named from the wrong corner is a tile that does not exist in the bucket.

*Reading across one.* Unchanged and deliberately so. `_read_cover_window`
still refuses a crop whose padded envelope spans two tiles with
`NotImplementedError`, and `worldcover_refiner` still counts that under
`spanning` without touching the stall budget - the guard Task 13 added, whose
test (`test_a_cell_whose_window_spans_two_tiles_is_not_evidence_that_the_bucket_died`)
is untouched and still passes. Mosaicking those cells would be a behaviour
change with a load-bearing test against it, for ~0.3% of cells; it is not in
this task.

The new `absent` outcome is the same argument one level out, and it is the
case the mirror actually creates: see below.

## How a missing tile is reported

Three distinct outcomes, all counted, none silent.

| situation | what happens | where it is counted |
|---|---|---|
| tile is in the mirror | opened as a file, no socket | `cover_refine.tiles.local` |
| tile is not in the mirror | falls back to the remote `/vsis3` path, still bounded by `read_cover_window`'s deadline | `cover_refine.tiles.remote` **and `missing_tiles`, by tile name** |
| tile is not published upstream | `WorldCoverTileAbsent` raised before any byte moves | `cover_refine.absent` and `cover_refine.tiles.absent_tiles`, by tile name |

The middle row is the silent-starvation guard. A mirror built over the wrong
footprints looks, from outside, exactly like a slow endpoint; naming the tiles
it fell back on is what tells them apart from the run report alone.
`scripts/fetch_worldcover_tiles.py --check` reports the same thing statically:
a tile the footprints need and the lock has never heard of is the *first* line
it prints.

The third row exists because WorldCover ships **land only**, so a tile list
derived from geometry necessarily names some tiles that are entirely ocean and
404 forever. Those are recorded in `SOURCES.lock.json` under `absent` with
their HTTP status, and `LocalFirstTileOpener` reads that set from the same lock
the fetcher writes, so the two cannot drift. Critically, `absent` does **not**
spend the stall budget: three cells over open water in a row would otherwise
shed an entire national pass and report a shortfall blaming a bucket that was
answering perfectly - which is precisely the bug Task 13 found on the tile
seam.

## The lock

`data/aerial/corpus/worldcover/SOURCES.lock.json`, matching
`scripts/fetch_strata_layers.py`'s shape: per tile the url, sha256, byte count
**and the grid** (width, height, crs, transform, dtype, nodata). Grid before
checksum in `verify_lock`, for the reason the strata lock gives: a
recompression is harmless, a regrid silently re-labels every crop measured off
it, and the proportions measured off it are what pick the quota unit.
`assert_worldcover_grid` refuses anything that is not EPSG:4326 at 1/12000
degree in uint8.

Resumable: a tile is skipped only when the lock has an entry **and** the file
on disk still verifies against it, so a truncated download - the normal outcome
of an interrupted transfer - is re-fetched rather than made permanent. The lock
is rewritten after every tile, because a lock written once at the end means an
interrupted fetch of 176 x 85 MB resumes from zero. Downloads land on a
`.part` and are renamed on success.

Licence: `esa_worldcover_ccby40@2026-07-29` was **already** archived under
`data/aerial/sources/licences/` and `esa_worldcover` is **already** declared in
`registry.yaml` under `stratification_sources` (with both versions and the
`[year]` attribution template). Nothing had to be added. `assert_licence_archived`
re-verifies the text against its recorded sha256 before a byte is fetched, so
the mirror cannot exist without the licence it is published under.

## TDD evidence

Tests written first and committed failing in `ba3b06f`:

```
10 failed, 74 passed          (+ 1 collection error: scripts/fetch_worldcover_tiles.py absent)
```

Then implemented; the same modules pass in `e427365`.

## The load-bearing proof

Requested: remove the local-tile preference and show that the "no network"
test fails. Deleting the `if path.exists(): ... return rasterio.open(path)`
branch from `LocalFirstTileOpener.__call__`:

```
FAILED test_corpus_label_cover.py::test_a_tile_on_disk_is_read_WITHOUT_touching_the_network
FAILED test_corpus_label_cover.py::test_the_opener_counts_are_safe_under_the_threads_the_refiner_uses
FAILED test_corpus_label_cover.py::test_a_real_window_read_off_a_local_tile_labels_the_crop
FAILED test_smoke_build_national.py::test_the_refiner_labels_from_the_LOCAL_mirror_and_never_opens_a_socket
4 failed, 80 passed
```

The last one is the refiner-level version: its injected remote opener raises
`AssertionError("went to the network")`, so the six cells can only be labelled
off the files on disk. Restored, all pass.

## The fetch

`python scripts/fetch_worldcover_tiles.py --plan` first, because the brief asks
for the number before the bytes:

```
176 tile(s) needed by the release-ready footprints
175 published, 1 not published (S51E177)
11579666716 bytes total (11.6 GB)
```

176 is well inside the ~300 estimate, so no stop was needed. Then the fetch:

**175 tiles, 11,579,666,716 bytes (11.6 GB), in 511 s** (~23 MB/s through the
same proxy that cannot sustain many concurrent ranged opens - one large
sequential GET per tile is the access pattern it likes, which is the whole
point of doing this once).

The 176th, **S51E177**, is open ocean south of New Zealand. It falls inside the
padded LINZ footprint by geometry and ESA does not publish it, because
WorldCover ships land only. It is in the lock under `absent` with its 404.

`python scripts/fetch_worldcover_tiles.py --check` re-verifies all 175 against
the lock (grid, size and sha256):

```
176 tile(s) needed by the release-ready footprints
worldcover mirror unchanged: 175 tile(s) on disk, 1 not published upstream
```

Every entry is 36000 x 36000, EPSG:4326, 1/12000 degree, uint8, nodata 0.

**Operational note for the merge.** The tiles are gitignored, so merging brings
the lockfile and not the 11.6 GB; they have to be moved or re-fetched
separately. **Resolved:** the controller moved them into the main checkout at
merge time and `--check` re-verified all 175 there (grid, size and sha256).

I originally wrote here that the mirror had been deleted by "a process outside
this session". That was wrong and is corrected: it was the controller moving
the 11.6 GB out of the worktree, at 11:06:54, the same minute as the merge
commit `ed784cc`. No third party, no mystery. What is true and worth keeping is
the consequence - it happened while a pass was still reading those files, and
that is where the clipped tail in the measurement below comes from.

If the mirror is ever absent, recovery is cheap and is the whole point of the
design: from the repo root,

```
python scripts/fetch_worldcover_tiles.py          # ~9 min, resumable
python scripts/fetch_worldcover_tiles.py --check  # verifies all 175
```

The lockfile in git is the record; it is what makes the re-fetch verifiable
rather than a second guess at what the mirror should contain.

**What a local read costs, measured on one mirrored tile on this host:** open +
250 x 250 window = **1.8 ms**, and a bare open + close is 0.8 ms. The remote
equivalent Task 13 measured through the proxy is ~150 ms warm - so ~83x, before
counting the opens that never came back at all. No dataset caching was added;
at 1.8 ms it is not the bottleneck.

## The deliverable measurement

### What completed: a full national pass at `--limit 200`

`--national --stop-after discovery --limit 200`, end to end, **500.6 s**. This
ran while the mirror was still being fetched, which makes it a better test than
a clean one: the refiner read 278 windows locally and fell back for 154, and
the report names the three tiles it fell back on.

```
reads 433   labelled 426   undecided 6   spanning 1   absent 0
failed 0    timeouts 0     abandoned 0   workers 16
tiles: local 278, remote 154,
       missing_tiles {N51E003: 30, N51E006: 66, N51E009: 58}
```

Realised family mix, 284 entries (= sum of per-block `final` minus
`shortfalls`, which reconciles exactly to `pool_entries`):

| unit | target | realised | share | design share |
|---|---|---|---|---|
| built | 122 | 104 | 36.6% | 36% |
| **agriculture** | 75 | **64** | 22.5% | 22% |
| **forest** | 61 | **52** | 18.3% | 18% |
| rural_village | 51 | 43 | 15.1% | 15% |
| water | 17 | 14 | 4.9% | 5% |
| **mountain** | 14 | **7** | 2.5% | 4% |
| TOTAL | 340 | 284 | | |

**Agriculture, forest and mountain are no longer empty.** They were the three
units nothing could fill, and refinement now fills them essentially at their
design share. Mountain is the one that lands short (7 of 14) and the report
says why in words, not by omission: the three refinable units share one pool of
undecided ground, so a per-unit supply figure can still be jointly infeasible,
and on this draw the refiner labelled the cells otherwise. Everything else in
`shortfalls` is the southern block losing cells to `index_unavailable` at
resolution - the LINZ index gap Task 11 declared, not a cover problem.

### Pilot scale, refinement isolated from the resolver — THIS COMPLETED

To separate the two I ran the same plans, the same `national_targets(50000)`,
the same seed and the same refiner with `tile_resolver=None` (discover_pool's
documented pre-Task-11 behaviour), which removes the STAC stage and leaves
exactly what this task changed. **It finished: draw + refine 2710 s, 2727 s
total (45 minutes), 74,697 pool entries.**

```
reads 140706   labelled 138388   undecided 1391   spanning 923   absent 0
failed 4       timeouts 4        abandoned 24834  workers 16
tiles: local 139619, remote 164,
       missing_tiles {N45E012: 95, N45E015: 69}
```

**139,619 of 140,706 reads (99.88%) came off local files.** That is the
~10⁵ proxied `/vsis3` reads this task existed to remove, removed and counted.
Realised family mix (`sum(blocks[].final) - sum(shortfalls)`, which reconciles
to 85,000 - 19,442 = 65,558):

| unit | target | realised | share | design share |
|---|---|---|---|---|
| built | 30,600 | 23,934 | 36.5% | 36% |
| **agriculture** | 18,700 | **15,587** | 23.8% | 22% |
| **forest** | 15,300 | **13,004** | 19.8% | 18% |
| rural_village | 12,750 | 7,822 | 11.9% | 15% |
| water | 4,250 | 3,910 | 6.0% | 5% |
| **mountain** | 3,400 | **1,301** | 2.0% | 4% |
| TOTAL | 85,000 | 65,558 | | |

**Agriculture, forest and mountain all fill at pilot scale.** The first two land
at or above their design share; mountain reaches 38% of its target, which is
the smallest unit and the one whose ground competes with the other two.

Three caveats, all stated rather than smoothed:

1. **The tail of this run was clipped, and the mix is therefore a LOWER
   BOUND.** The mirror directory was moved out from under the running pass at
   11:06:54 - the controller relocating the 11.6 GB into the main checkout at
   merge time, which it has owned in the ledger; the run started ~10:20 and
   ended ~11:05. That is exactly where `missing_tiles` (164 reads, only the two
   Slovenian tiles), the 4 timeouts and the 24,834 `abandoned` come from: the
   files vanished mid-pass, the refiner fell back to the bucket, the bucket
   stalled three times consecutively, and the stall guard shed the remainder.
   ~24,834 cells were never offered a label, so the real shares are at least as
   good as the table above. It is also, accidentally, the best evidence in this
   report that the liveness work holds: the storage disappeared mid-pass and
   the run **returned a report naming the tiles** instead of wedging - which is
   precisely the failure mode this whole workstream has been closing.
2. `pool_entries` is 74,697 but the shortfall ledger reconciles to 65,558, a
   gap of 9,139. At `--limit 200` the two agreed exactly. I did not chase it;
   it may mean the pool can exceed the sum of block `final`s at scale, which is
   worth a look before anyone quotes a per-unit share from this table as final.
3. `spanning` is 923 of 140,706 (0.66%) - the tile-seam cells, still refused
   rather than mosaicked, and still not touching the stall budget.

### `--limit 50000` end to end

The full command, resolver included, **did not finish inside this session** -
it was killed at ~57 minutes still in discovery - and I am reporting that
rather than a number I did not measure. The reason was measured on the running
process, not guessed:
steady CPU, **one** open socket to the site proxy, in `driver_tile_resolver` at
~1.1 s per STAC query. Task 12 predicted this exact bill and deferred it in
writing: *"NAIP's absolute query cost at 50k crops is ~29,750 cells x 0.97
q/cell... Watch the first national run."* At ~1.1 s that is hours, and none of
it is WorldCover. The wedge signature was 38 s of CPU with **zero** sockets;
this is the opposite.

So the honest state of the deliverable:

- **Refinement no longer wedges, it runs off local files, and it fills the
  three empty units at pilot scale.** 140,706 reads, 99.88% local, 45 minutes.
- **A 50,000-crop discovery still does not complete in under an hour**, and the
  bottleneck that remains is the STAC tile resolver, not the WorldCover path.

To collect it, the command is unchanged and the mirror is now in place, so it
needs no setup:

```
python scripts/smoke_build.py --national --stop-after discovery --limit 50000 \
       --out <dir>
```

and the realised mix is `sum(blocks[].final) - sum(shortfalls)` per unit from
`<dir>/smoke_report.json` (see caveat 2 above on how that reconciles). Expect
the wall clock to be dominated by `discovery.tile_resolve.queries`, and read
`discovery.cover_refine.tiles` to confirm `remote == 0` - with all 175 tiles
mirrored, a national pass should make **no WorldCover network requests at
all**.

## Concerns

1. **The STAC tile resolver is now the long pole, and it is the same disease
   one stage over.** Refinement is no longer what a national pass waits on;
   `driver_tile_resolver` is. Task 12 deferred exactly this: *"NAIP's absolute
   query cost at 50k crops is ~29,750 cells x 0.97 q/cell, bounded at 25,638
   buckets/pass x 4 passes. Watch the first national run."* Measured here at
   `--limit 200`: 261 queries, ~1.1 s each through the same site proxy, which
   is most of that run's 500 s. Scaled to 50,000 that is hours, and the process
   sits at ~2% of one core with **one** open socket while it happens. The
   remedy is the one this task just applied: fetch the index once, query it
   locally. It is not a WorldCover problem and was not in scope, but it is now
   the thing standing between this pipeline and a 50,000-crop dataset.

2. **The tile seam is still refused, not mosaicked.** A crop straddling two
   3 degree tiles is `spanning` and undecided (~0.3% of cells). With both tiles
   now on local disk, mosaicking is cheap - but a load-bearing Task 13 test
   asserts the current refusal, so changing it is a deliberate decision, not a
   drive-by.

3. **An `absent` tile is never re-asked.** If ESA publishes S51E177 one day,
   nothing here notices - `--check` skips absent tiles by design, because
   re-probing them is what resumability exists to avoid. A `--refresh-absent`
   flag is the obvious fix if it ever matters.

4. **11.6 GB is gitignored**, so a fresh checkout or a new host must run the
   fetcher (511 s) before a national pass performs. `--check` re-hashes the
   whole 11.6 GB, which takes about a minute - fine for a release gate, too
   slow to put in a hot path.

5. **`cover_labels` (stage 3) also reads the mirror now** and reports the same
   `tiles` block, but `--stop-after discovery` never reaches it, so that half
   is covered by unit tests only.

6. Found and fixed in passing: **`python scripts/smoke_build.py --help`
   crashed** on a literal `%` in the `--no-cover-refine` help string, so the
   tool had no usable help at all. Pinned by `test_help_renders`.
