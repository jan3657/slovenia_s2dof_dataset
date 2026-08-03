# Task 14: fetch WorldCover tiles once, locally — stop reading 85,000 cells remotely

**Why this exists.** Refinement is what fills agriculture (22%), forest (18%) and
mountain (4%) — 44% of the design mix, currently empty. Task 13 made it work and
parallelised it, but a national pass **wedges**: the controller launched one at
`--limit 50000` and watched it sit at 38 s of CPU with 73 threads and **zero open
sockets** for seven minutes before killing it.

**The cause, measured by the controller.** A single tile is fine: 150 scattered
reads from one open `/vsis3` handle ran at **21.3 reads/s with zero failures**.
What breaks is the *number of distinct tiles*. WorldCover ships 3°×3° tiles, and
**CONUS alone spans ~180 of them**; the full set of release-ready footprints spans
several hundred. Each is a separate `/vsis3` open through the institutional proxy,
and that is what collapses. Task 13 measured the same wall from the other side —
32 requests then ~8 more in 460 s.

This project has a standing precedent for exactly this shape: GHSL's two rasters
are **downloaded once and read locally** (`scripts/fetch_strata_layers.py`), which
is why stratification is an array lookup instead of a network read. WorldCover
should work the same way.

**The arithmetic that makes it obvious.** One tile is **85,040,674 bytes** on the
wire (measured). Even 300 tiles is ~25 GB — against a 2 TB budget, and against
the ~10⁵ remote reads it replaces.

**Files:**
- Create: `scripts/fetch_worldcover_tiles.py`
- Modify: `data/aerial/corpus/label_cover.py` and/or `scripts/smoke_build.py`
  (`worldcover_refiner`) so the refiner reads local tiles when present
- Test: the corresponding test modules

## Requirements

1. **Fetch only the tiles the footprints actually need.** Do not mirror the
   global set. Derive the required tile list from the release-ready product
   footprints (the same coverage geometry national discovery already uses),
   report how many tiles that is and their total bytes, and fetch exactly those.

2. **Follow the existing precedent.** `scripts/fetch_strata_layers.py` already
   does this job for GHSL: `--check` flag, a `SOURCES.lock.json` recording url,
   sha256 and grid geometry per file, licence archived under
   `data/aerial/sources/licences/`. Match it. WorldCover is CC-BY-4.0 and its
   licence ref (`esa_worldcover_ccby40@2026-07-29`) is already in the tree —
   check whether a registry entry exists and add one if not.

3. **The refiner prefers local, falls back to remote.** If a needed tile is not
   on disk, the existing remote path still works — bounded by the deadline guard
   already in `read_cover_window`. A missing tile must be *reported*, never
   silently turned into an undecided cell. This project has closed five
   silent-starvation bugs; do not add a sixth.

4. **Resumable.** Fetching several hundred × 85 MB will be interrupted at some
   point. Skip tiles already present and verified, exactly as the crop fetcher
   skips crops with sidecars.

5. **Tiles are gitignored**, like the GHSL rasters. The lockfile is what git
   tracks.

## Testing

- The tile list derived from a known footprint is exactly the expected set —
  including the boundary case where a footprint straddles a tile seam. Task 13
  found a real tile-seam bug (`NotImplementedError`, pure geometry) that was
  feeding the stall counter; make sure the seam case is covered.
- The refiner reads a local tile when present and does not touch the network.
- A missing tile is reported with a counted reason, not silently undecided.
- **Load-bearing proof:** remove the local-tile preference and show the test that
  asserts "no network" fails.

No unit test may reach the network — synthesise small local tiles in `tmp_path`.

## Verification

After the suite passes: fetch the real tile set (this WILL take a while — it is
bounded, resumable and the whole point), then run
`--national --stop-after discovery --limit 50000` and report the realised family
mix and wall-clock. **That run is the deliverable measurement**: does refinement
now complete at pilot scale, and do agriculture/forest/mountain fill?

## Global constraints

- Repo root `/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset`, branch
  `design/aerial-source-registry`, head at merge time.
- Baseline: `python -m pytest data/aerial -q` → **1530 passed**. None may be
  weakened, skipped or deleted. Run the FULL suite before committing.
- Stage files **by path**. Commit early and often — four sessions in this project
  have ended or stalled mid-flight and only committed work survived.
- Commit style: `subsystem: imperative summary`, then prose explaining *why*,
  ending with `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`.
