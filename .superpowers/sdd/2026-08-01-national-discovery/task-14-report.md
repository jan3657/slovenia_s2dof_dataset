# Task 14 report: the WorldCover tile mirror

Branch `worktree-agent-a73d6ffc8d81f2cc6`. Commits:

- `ba3b06f` worldcover: the failing tests for a local tile mirror
- `e427365` worldcover: mirror the tiles the footprints need, read them locally
- (see `git log`) the lockfile and this report

Full suite: **PENDING**.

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

**What a local read costs, measured on one mirrored tile on this host:** open +
250 x 250 window = **1.8 ms**, and a bare open + close is 0.8 ms. The remote
equivalent Task 13 measured through the proxy is ~150 ms warm - so ~83x, before
counting the opens that never came back at all. No dataset caching was added;
at 1.8 ms it is not the bottleneck.

## The deliverable measurement

PENDING

## Concerns

PENDING
