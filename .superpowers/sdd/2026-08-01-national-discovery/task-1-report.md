# Task 1 report: fetch and lock the strata layers

Branch: `worktree-agent-a627b407c1cdff38c` (worktree at
`.claude/worktrees/agent-a627b407c1cdff38c`)

## What I implemented

`scripts/fetch_strata_layers.py`, shaped after `scripts/fetch_admin_boundaries.py`:
same `--check` flag, same repo-root cwd guard, same relative output roots, same
`archive_licence` into `data/aerial/sources/licences/`, same "paste into
registry.yaml" hand-off at the end.

- `RasterLock` — frozen dataclass carrying `url`, `sha256`, `width`, `height`,
  `crs`, `transform` (6 floats), `dtype`, `nodata`. `RasterLock.of(path, url)`
  reads them with rasterio and streams the sha256 in 1 MB blocks.
  `to_json`/`from_json` round-trip through the lockfile; `from_json` restores
  `transform` to a tuple, which is what makes two locks compare equal.
- `verify_lock(lock, path)` — list of human-readable problems, empty when clean.
  **Grid first, checksum last.** A republished raster changes both, and only the
  grid line says whether the pool has to be rebuilt; a checksum-only report would
  make a recompression look like a regrid.
- `assert_expected_grid` — refuses anything that is not 36082x18000, ESRI:54009,
  1000 m pixels, with the documented NoData, and refuses two rasters whose
  transforms differ. Cell-alignment is the reason a single cell index can address
  both layers, so it is a stop, not a warning.
- `strata_paths() -> (built_s, smod)` for Task 2.
- `main(argv)` — downloads both zips **streamed to disk** (`stream=True`,
  1 MB chunks; BUILT-S is 146 MB and is never held in memory), extracts the one
  `.tif` from each with `shutil.copyfileobj` (refusing an archive that holds two),
  deletes the zip, writes `SOURCES.lock.json`, archives the licence. `--check`
  verifies locally against the lockfile and exits 1 on drift.

`.gitignore` gained `data/aerial/corpus/strata/*` with the lockfile negated,
worded and placed next to the boundary-layer rule it mirrors.

## TDD evidence

**RED** — `data/aerial/tests/test_fetch_strata_layers.py` written first, verbatim
from the brief, then:

```
$ python -m pytest data/aerial/tests/test_fetch_strata_layers.py -q
E       ModuleNotFoundError: No module named 'scripts.fetch_strata_layers'
3 failed in 1.21s
```

Expected, and expected *for the right reason*: the failure is the missing module,
not a missing fixture or a broken import path — which also proves in passing that
`scripts.` is importable from the test at all. Committed at that point (`2b67f73`).

**GREEN**

```
$ python -m pytest data/aerial/tests/test_fetch_strata_layers.py -q
...                                                                      [100%]
3 passed in 4.23s
```

**Full suite**

```
$ python -m pytest data/aerial -q
1395 passed, 3 skipped, 19 warnings in 378.82s
```

Reconciled against the stated baseline of 1395 passed. Collection is 1395 without
my file and 1398 with it, so my three tests are collected and pass. The 3 skips
are pre-existing and environment-shaped, not regressions:
`test_corpus_boundaries.py:198/205/213`, whose `needs_layers` marker skips when
`data/aerial/corpus/boundaries/*.geojson` is absent — and it is absent in a fresh
worktree, because those layers are gitignored derived data. So the baseline in
this worktree is 1392 passed + 3 skipped, plus my 3 = 1395 passed + 3 skipped.
(My own tests deliberately need no such marker: they build a 4x3 synthetic raster
in `tmp_path` and never touch the real 180 MB layers or the network.)

## What was actually fetched (Step 5)

```
$ python scripts/fetch_strata_layers.py
ghsl_built_s_2020: 36082x18000 ESRI:54009 uint32 nodata=4294967295.0
  sha256 c3998b5c308791c84974a8a0447d7ef4296f6ebd5914bcf4d21a24d39fca43c5
ghsl_smod_2020: 36082x18000 ESRI:54009 int16 nodata=-200.0
  sha256 1e2d7d7a6994b0458fc5d6ff985fb872f27841162b1808a3d52e32ae1a4953a0

$ python scripts/fetch_strata_layers.py --check
strata rasters unchanged: ghsl_built_s_2020, ghsl_smod_2020   # exit 0
```

sha256 values are of the **extracted GeoTIFFs**, not the zips — that is what
`--check` can verify without re-downloading 180 MB.

| | built_s_1km.tif | smod_1km.tif |
|---|---|---|
| width x height | 36082 x 18000 | 36082 x 18000 |
| crs | ESRI:54009 | ESRI:54009 |
| dtype | uint32 | int16 |
| nodata | 4294967295.0 | -200.0 |
| transform | `[1000, 0, -18041000, 0, -1000, 9000000]` | identical |
| size on disk | 100,445,297 B | 17,958,428 B |

Everything the controller stated holds: same size, same CRS, same 1 km pixel,
**byte-identical transforms** (so the two are cell-aligned), documented NoData in
both. Licence: JRC `copyright.txt`, archived verbatim as
`eu_jrc_ghsl_ccby40@2026-08-02` — "(c) European Union, 1995-2026 … licensed under
the Creative Commons Attribution 4.0 International (CC BY 4.0) licence",
text_sha256 `f20723519a580fb35b3499870f0b1baea54f483195105416e547f0014f1610d2`.

Sanity check beyond "the file opened", at Ljubljana (14.506, 46.056 -> the same
row/col 3545/19198 in both rasters): SMOD class **30** (urban centre) and
**332,405 m2** built-up in that cell (33% of a km2). Both plausible, and the
shared index confirms the alignment empirically rather than only from metadata.

## How `scripts/` is importable, and why

**No change was needed, and I made none.** `data/aerial/tests/__init__.py`,
`data/aerial/__init__.py` and `data/__init__.py` all exist, so pytest walks the
package chain up to the repo root and inserts *that* on `sys.path`; `scripts/`
then imports as a PEP 420 namespace package. `data/aerial/tests/test_smoke_build.py`
already relies on exactly this (`import scripts.smoke_build`). Adding
`scripts/__init__.py` would have been a second pattern for something already
working — the brief's fallback, not its preference.

## Files changed

- `scripts/fetch_strata_layers.py` (new)
- `data/aerial/tests/test_fetch_strata_layers.py` (new)
- `.gitignore` (strata rule)
- `data/aerial/corpus/strata/SOURCES.lock.json` (new, tracked)
- `data/aerial/sources/licences/eu_jrc_ghsl_ccby40@2026-08-02.{txt,json}` (new, tracked)

Untracked and deliberately so: the two `.tif`s (verified with `git check-ignore`).

Commits: `2b67f73` (RED test), `af29e35` (implementation, GREEN),
`d3d4c2c` (lockfile + licence archive), plus this report.

## Self-review findings

- **Dropped the unused `import pytest`** from the brief's test text. It was
  otherwise verbatim; the RED run above was made with it present.
- **Exercised the `--check` failure paths at the CLI**, which the unit tests only
  cover at function level: with `smod_1km.tif` moved aside it prints
  `data/aerial/corpus/strata/smod_1km.tif is missing; run without --check to
  fetch it` and exits **1**; restored, exits **0**; run from `scripts/` it refuses
  with the repo-root message and exits **1**.
- **Ordering in `verify_lock` is load-bearing, not incidental.** The changed-grid
  test passes only because geometry is compared before bytes; a future reorder
  would break it, which is the point.
- `assert_expected_grid` runs *after* both rasters are on disk, so a grid mismatch
  leaves the tifs in place and no lockfile — a re-run after a fix costs nothing,
  and the half-state is not mistakable for a good build.
- `_check` reports a layer absent from the lockfile as its own problem rather than
  raising `KeyError`.

## Concerns

1. **`strata_paths()` returns repo-root-relative paths**, so it is cwd-dependent.
   This is deliberate consistency with `BOUNDARIES_ROOT` and the rest of
   `data/aerial/corpus/`, and `main` enforces the cwd — but Task 2 should be aware
   it must run from the repo root, or should resolve against a root itself.
2. **No `registry.yaml` entry was added** for `eu_jrc_ghsl_ccby40`. The brief
   scopes Task 1 to the fetch, the lock and the licence archive, and the script
   prints the `text_sha256` to paste exactly as `fetch_admin_boundaries.py` does.
   The layer steers sampling and contributes no released pixels, but if the gate
   expects every archived licence to be registered, that is a small follow-up.
3. **Drift detection is local, not upstream.** `--check` verifies the rasters on
   disk against the lockfile; unlike the boundaries' BKG md5 sidecar, JRC publishes
   no cheap checksum, so noticing that JRC *republished* would mean re-downloading
   180 MB. Both URLs are version-pinned (`V1-0`, `V2-0`), which is the mitigation.
4. The whole 187 MB download completed in 6.5 s through the proxy, which is fast
   enough to be worth stating plainly: sizes and sha256s were re-verified after
   the fact and the Ljubljana spot-check reads correctly, so the files are complete.
5. **The rasters live in this worktree only.** `data/aerial/corpus/strata/*.tif`
   is gitignored, so merging the branch brings the lockfile but not the 180 MB;
   whoever runs Task 2 in the main checkout must run
   `python scripts/fetch_strata_layers.py` once there (or copy the two files from
   `.claude/worktrees/agent-a627b407c1cdff38c/data/aerial/corpus/strata/`).
