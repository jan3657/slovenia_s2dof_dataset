# National-Scale Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace hand-placed AOIs with footprint-wide, stratified discovery so a 50,000-crop pilot can be pooled — the harness today ceilings at ~672 crops.

**Architecture:** Two small global rasters (GHS-BUILT-S, GHS-SMOD; ~180 MB, CC BY 4.0, same verified-aligned 1 km equal-area grid) classify candidate cells by a local array lookup instead of a network read. A footprint index enumerates non-overlapping lattice cells per product from each route's own catalogue. A seeded sampler draws, classifies and fills six quota units, refusing to spin against a quota the census proves unreachable. Output is a `PoolResult`, which Task 9's existing `write_pool` already persists.

**Tech Stack:** Python 3.11, numpy, rasterio, shapely/geopandas (already used by `boundaries.py`), pytest.

**Spec:** `docs/superpowers/specs/2026-08-01-national-discovery-design.md`

## Global Constraints

- **No test may reach the network.** Strata rasters in tests are small synthetic arrays written to `tmp_path`, never the real 180 MB files.
- **None of the 1395 existing tests may be weakened, skipped, or deleted.** Baseline: `python -m pytest data/aerial -q` → `1395 passed`.
- **Run the full suite before every commit.** Not a subset.
- **Stage files by path.** `git add -A` is forbidden — `data/aerial/corpus_smoke/inspection/` is untracked and belongs to no task.
- **Determinism:** same seed + same footprint + same strata → same candidate set, asserted per task.
- **Crops stay non-overlapping** (parent spec §4). `lattice.py` already guarantees this; no task may widen it.
- Absolute paths in all commands. Repo root: `/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset`.
- Commit style: `subsystem: imperative summary`, then prose explaining *why*, ending with `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`.

## Controller decisions recorded here (not open questions)

- **Southern block.** `southern` supply is 0.8x its 15% share (NZ has 2,153 km² of ≥10%-built ground against 2,831 needed) and has exactly one release-ready source. For the pilot, the sampler caps a block at its measured supply and redistributes the deficit **proportionally to blocks with headroom**, recording the deviation in the report. Promoting an Australian source is the real fix for 250k and is registry/gate work, out of scope here.
- **Quota units.** Six, per spec D1: built 36%, agriculture 22%, forest 18%, rural_village 15%, water 5%, mountain 4%. The ten-family RemoteCLIP label is still assigned and recorded per crop; only the quota unit changes.
- **Built threshold.** ≥10% built surface for the pilot, recorded in the report as a parameter.

## File Structure

| File | Responsibility |
|---|---|
| `scripts/fetch_strata_layers.py` (**create**) | Download, verify and lock the two GHSL rasters; archive the licence |
| `data/aerial/corpus/strata.py` (**create**) | Load the rasters; classify a cell → quota family; census a footprint |
| `data/aerial/tests/test_corpus_strata.py` (**create**) | Classification and census tests on synthetic rasters |
| `data/aerial/corpus/footprint_index.py` (**create**) | Per-product footprints → non-overlapping candidate cells |
| `data/aerial/tests/test_corpus_footprint_index.py` (**create**) | Enumeration and determinism tests |
| `data/aerial/corpus/discover_pool.py` (**create**) | Seeded quota-filling sampler → `PoolResult` |
| `data/aerial/tests/test_corpus_discover_pool.py` (**create**) | Sampler determinism, shortfall pre-check, no-spin |
| `data/aerial/corpus/plan_pool.py` (**modify**) | Six-unit family shares |
| `data/aerial/corpus/allocate.py` (**modify**) | Quota table over six units |
| `scripts/smoke_build.py` (**modify**) | Use national discovery instead of hand-placed AOIs |
| `Sd35l_aerial_dataset_v1.4.md` (**create**) | The §7 amendment with changelog |

---

## Task 1: Fetch and lock the strata layers

**Files:**
- Create: `scripts/fetch_strata_layers.py`
- Test: `data/aerial/tests/test_fetch_strata_layers.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `STRATA_DIR = data/aerial/corpus/strata/`, containing `built_s_1km.tif`, `smod_1km.tif`, `SOURCES.lock.json`. Also `strata_paths() -> tuple[Path, Path]` returning `(built_s, smod)`, imported by Task 2.

Follow `scripts/fetch_admin_boundaries.py` exactly — same argument shape (`--check`), same lockfile shape (url, sha256, and here also raster width/height/crs), same licence archiving into `data/aerial/sources/licences/`.

URLs (verified reachable anonymously, CC BY 4.0):

```
BUILT_S = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
           "GHS_BUILT_S_GLOBE_R2023A/GHS_BUILT_S_E2020_GLOBE_R2023A_54009_1000/"
           "V1-0/GHS_BUILT_S_E2020_GLOBE_R2023A_54009_1000_V1_0.zip")
SMOD    = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
           "GHS_SMOD_GLOBE_R2023A/GHS_SMOD_E2020_GLOBE_R2023A_54009_1000/"
           "V2-0/GHS_SMOD_E2020_GLOBE_R2023A_54009_1000_V2_0.zip")
LICENCE = ("https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/"
           "GHS_SMOD_GLOBE_R2023A/copyright.txt")
```

Each zip contains one `.tif` alongside other files; extract only the `.tif`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_fetch_strata_layers.py`. It must NOT download. Test the lockfile-verification logic against a synthetic raster written to `tmp_path`.

```python
"""The lock must notice when a strata raster changes under us.

The rasters are the basis of every quota decision in the corpus. If JRC
republishes and the grid shifts, silent drift would re-stratify the whole
pool. So the lock records geometry, not just bytes.
"""
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin


def _raster(path, width=4, height=3, value=7):
    with rasterio.open(path, "w", driver="GTiff", width=width, height=height,
                       count=1, dtype="uint32", crs="ESRI:54009",
                       transform=from_origin(0, 0, 1000, 1000)) as dst:
        dst.write(np.full((height, width), value, dtype="uint32"), 1)
    return path


def test_verify_detects_a_changed_grid(tmp_path):
    from scripts.fetch_strata_layers import RasterLock, verify_lock

    tif = _raster(tmp_path / "built_s_1km.tif")
    lock = RasterLock.of(tif, url="https://example.invalid/x.zip")
    assert verify_lock(lock, tif) == []

    _raster(tif, width=5)                      # grid changed, not just bytes
    problems = verify_lock(lock, tif)
    assert problems and "width" in problems[0]


def test_verify_detects_a_missing_file(tmp_path):
    from scripts.fetch_strata_layers import RasterLock, verify_lock

    tif = _raster(tmp_path / "smod_1km.tif")
    lock = RasterLock.of(tif, url="https://example.invalid/y.zip")
    tif.unlink()
    problems = verify_lock(lock, tif)
    assert problems and "missing" in problems[0]


def test_lock_round_trips_through_json(tmp_path):
    from scripts.fetch_strata_layers import RasterLock

    tif = _raster(tmp_path / "built_s_1km.tif")
    lock = RasterLock.of(tif, url="https://example.invalid/x.zip")
    assert RasterLock.from_json(json.loads(json.dumps(lock.to_json()))) == lock
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset
python -m pytest data/aerial/tests/test_fetch_strata_layers.py -q
```
Expected: FAIL — `ModuleNotFoundError: No module named 'scripts.fetch_strata_layers'`.

Note `scripts/` has no `__init__.py`; `fetch_admin_boundaries.py` is imported in tests via the same mechanism the existing suite uses. Check `data/aerial/tests/` for how an existing test imports a `scripts/` module and follow it. If none does, add `scripts/__init__.py` — it is the smallest change that makes the module importable, and note it in your report.

- [ ] **Step 3: Write the implementation**

`RasterLock` is a frozen dataclass carrying `url`, `sha256`, `width`, `height`, `crs`, `transform` (6 floats), `dtype`, `nodata`. `RasterLock.of(path, url)` reads them with rasterio. `verify_lock(lock, path)` returns a list of human-readable problem strings, empty when clean. `main(argv)` downloads both zips, extracts the single `.tif` from each to `STRATA_DIR`, writes `SOURCES.lock.json`, archives the licence text with its sha256 sidecar, and with `--check` verifies instead of downloading, exiting 1 on drift.

Guard the download with the same `certifi`/`requests` posture `fetch_admin_boundaries.py` uses, and stream to disk rather than into memory — BUILT-S is 146 MB.

- [ ] **Step 4: Run test to verify it passes**

```bash
python -m pytest data/aerial/tests/test_fetch_strata_layers.py -q
```
Expected: 3 passed.

- [ ] **Step 5: Fetch the real layers, once**

```bash
python scripts/fetch_strata_layers.py
python scripts/fetch_strata_layers.py --check
```
Expected: the second command prints a clean verification and exits 0. Record the two sha256 values in your report. **Add `data/aerial/corpus/strata/*.tif` to `.gitignore`** — they are 180 MB of redistributable-but-large data, and the lockfile is what git tracks, exactly as the boundary layers do.

- [ ] **Step 6: Run the full suite and commit**

```bash
python -m pytest data/aerial -q
git add scripts/fetch_strata_layers.py data/aerial/tests/test_fetch_strata_layers.py .gitignore data/aerial/corpus/strata/SOURCES.lock.json
git commit -m "strata: fetch and lock the two rasters every quota now rests on

..."
```

---

## Task 2: Classify a cell

**Files:**
- Create: `data/aerial/corpus/strata.py`
- Test: `data/aerial/tests/test_corpus_strata.py`

**Interfaces:**
- Consumes: `strata_paths()` from Task 1.
- Produces:
  - `QUOTA_FAMILIES = ("built", "agriculture", "forest", "rural_village", "water", "mountain")`
  - `class Strata` with `Strata.load(built_s: Path, smod: Path) -> Strata` and `classify(lon: float, lat: float) -> str | None` returning a member of `QUOTA_FAMILIES` or `None` for nodata
  - `BUILT_FRACTION_THRESHOLD = 0.10`
  - `census(strata, geom_wgs84) -> dict[str, int]` — km² per family inside a WGS84 geometry

**Classification rule**, in this order (the order is the spec's D2 and must not be reordered):

1. built fraction ≥ `BUILT_FRACTION_THRESHOLD` → `"built"`
2. SMOD class 13 (rural cluster) → `"rural_village"`
3. SMOD class 10 (water) → `"water"`
4. otherwise `None` — the natural split needs WorldCover and is Task 5's job, not this one.

Returning `None` rather than guessing is deliberate: a cell whose family cannot be decided from the local rasters must be *refined*, not defaulted.

- [ ] **Step 1: Write the failing test**

```python
"""Cell classification from the two local rasters.

Built fraction leads because an aerial crop shows FORM: measured globally,
48% of what SMOD calls built is under 5% built by surface - populated
peri-urban cells that would photograph as fields.
"""
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

MOLLWEIDE = "ESRI:54009"


def _pair(tmp_path, built_vals, smod_vals):
    """Two 1 km rasters on one aligned grid, as the real pair is."""
    h, w = np.asarray(built_vals).shape
    tr = from_origin(0, 0, 1000, 1000)
    b = tmp_path / "built.tif"
    s = tmp_path / "smod.tif"
    for path, vals, dtype in ((b, built_vals, "uint32"), (s, smod_vals, "int16")):
        with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1,
                           dtype=dtype, crs=MOLLWEIDE, transform=tr) as dst:
            dst.write(np.asarray(vals, dtype=dtype), 1)
    return b, s


def test_built_fraction_leads_over_the_smod_class(tmp_path):
    from data.aerial.corpus.strata import Strata

    # cell 0: SMOD says suburban (21) but only 2% built -> NOT built
    # cell 1: SMOD says very-low-density rural (11) but 30% built -> built
    b, s = _pair(tmp_path, [[20_000, 300_000]], [[21, 11]])
    st = Strata.load(b, s)
    assert st.classify_cell(0, 0) != "built"
    assert st.classify_cell(1, 0) == "built"


def test_rural_cluster_becomes_rural_village(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[0]], [[13]])
    assert Strata.load(b, s).classify_cell(0, 0) == "rural_village"


def test_undecidable_cells_return_none_rather_than_a_default(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[0]], [[11]])          # rural, natural split unknown
    assert Strata.load(b, s).classify_cell(0, 0) is None


def test_nodata_is_not_classified(tmp_path):
    from data.aerial.corpus.strata import Strata

    b, s = _pair(tmp_path, [[4294967295]], [[-200]])
    assert Strata.load(b, s).classify_cell(0, 0) is None
```

- [ ] **Step 2: Run test to verify it fails**

```bash
python -m pytest data/aerial/tests/test_corpus_strata.py -q
```
Expected: FAIL — `ModuleNotFoundError` / `ImportError: cannot import name 'Strata'`.

- [ ] **Step 3: Write the implementation**

`Strata.load` opens both rasters, asserts they are cell-aligned (same width, height, transform, crs) and raises a named error if not — a misaligned pair would silently mis-stratify everything. It reads both into memory (18 MB + 146 MB is fine on this host) as numpy arrays.

`classify_cell(col, row)` is the array-index form used by the tests; `classify(lon, lat)` wraps it by transforming WGS84 → Mollweide and then `~transform * (x, y)`.

`NODATA_BUILT = 4294967295` and `NODATA_SMOD = -200` are module constants with a comment recording that the BUILT-S value is documented by JRC and the SMOD value was observed directly in the raster.

- [ ] **Step 4: Run test to verify it passes**

Expected: 4 passed.

- [ ] **Step 5: Run the full suite and commit**

---

## Task 3: Census a footprint, and refuse the unreachable

**Files:**
- Modify: `data/aerial/corpus/strata.py`
- Test: `data/aerial/tests/test_corpus_strata.py`

**Interfaces:**
- Consumes: `Strata` from Task 2.
- Produces: `census(strata, geom_wgs84) -> dict[str, int]` (km² per family, plus key `"undecided"`), and `shortfalls(census, targets) -> dict[str, int]` returning family → deficit for families whose supply is below target.

This is the pre-check that spec D5 requires: a quota whose supply is provably below target must be reported **before** any drawing, so the sampler never spins against it.

- [ ] **Step 1: Write the failing test**

```python
def test_census_counts_km2_per_family(tmp_path):
    from data.aerial.corpus.strata import Strata, census
    from shapely.geometry import box

    # 2x2 km: one built, one rural cluster, two undecidable
    b, s = _pair(tmp_path, [[300_000, 0], [0, 0]], [[21, 13], [11, 11]])
    st = Strata.load(b, s)
    got = census(st, box(-180, -90, 180, 90))
    assert got["built"] == 1
    assert got["rural_village"] == 1
    assert got["undecided"] == 2


def test_shortfalls_name_only_the_families_that_cannot_be_filled():
    from data.aerial.corpus.strata import shortfalls

    got = shortfalls({"built": 100, "water": 5}, {"built": 40, "water": 50})
    assert got == {"water": 45}
```

- [ ] **Step 2: Run test to verify it fails**

Expected: FAIL — `ImportError: cannot import name 'census'`.

- [ ] **Step 3: Write the implementation**

`census` masks the strata arrays by the geometry (reproject the geometry to Mollweide, `rasterio.features.geometry_mask`) and counts classified cells. Because the grid is equal-area, a count *is* a km² figure — put that in the docstring, it is the property the whole design leans on.

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Reproduce the spec's census numbers**

```bash
python scripts/smod_census.py
```
Expected: the four-block table from the spec §2. Then write a short script using the new `census()` over the same admin geometries and confirm it agrees with `smod_census.py` to within rounding. **If it disagrees, stop and report** — one of the two is wrong and shipping either would poison every quota decision.

- [ ] **Step 6: Run the full suite and commit**

---

## Task 4: Enumerate candidate cells from real footprints

**Files:**
- Create: `data/aerial/corpus/footprint_index.py`
- Test: `data/aerial/tests/test_corpus_footprint_index.py`

**Interfaces:**
- Consumes: existing `data/aerial/corpus/lattice.py` (non-overlapping 1024 m cells in a CRS) and `data/aerial/corpus/boundaries.py`.
- Produces: `candidate_cells(footprint_wgs84, crs, seed, limit) -> tuple[CellRef, ...]` where `CellRef` is a frozen dataclass of `(crs, col, row, bbox)`. Deterministic under `seed`.

Read `lattice.py` first and reuse its cell minting; do not invent a second lattice. Crops must stay non-overlapping (parent spec §4).

- [ ] **Step 1: Write the failing test**

```python
def test_cells_tile_the_footprint_without_overlapping():
    from shapely.geometry import box
    from data.aerial.corpus.footprint_index import candidate_cells

    cells = candidate_cells(box(14.50, 46.05, 14.53, 46.07),
                            crs="EPSG:3794", seed=1, limit=50)
    assert cells
    boxes = [c.bbox for c in cells]
    assert len(set(boxes)) == len(boxes)                      # no duplicates
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2]
                        and a[1] < b[3] and b[1] < a[3]), "cells overlap"


def test_enumeration_is_deterministic_under_seed():
    from shapely.geometry import box
    from data.aerial.corpus.footprint_index import candidate_cells

    f = box(14.50, 46.05, 14.60, 46.10)
    a = candidate_cells(f, crs="EPSG:3794", seed=7, limit=40)
    b = candidate_cells(f, crs="EPSG:3794", seed=7, limit=40)
    assert a == b
    assert candidate_cells(f, crs="EPSG:3794", seed=8, limit=40) != a


def test_limit_is_respected():
    from shapely.geometry import box
    from data.aerial.corpus.footprint_index import candidate_cells

    cells = candidate_cells(box(14.0, 46.0, 15.0, 47.0),
                            crs="EPSG:3794", seed=1, limit=25)
    assert len(cells) == 25
```

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write the implementation**

Project the footprint into `crs`, compute the lattice index range covering its bounds, and draw `limit` cells from that range with `random.Random(seed)` **without materialising the full range** — a national footprint is millions of cells and building the list would be the memory bug that stops the pilot. Draw index pairs directly, reject those whose cell centre falls outside the footprint, and keep drawing until `limit` accepted or a draw budget is exhausted.

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Run the full suite and commit**

---

## Task 5: The sampler

**Files:**
- Create: `data/aerial/corpus/discover_pool.py`
- Test: `data/aerial/tests/test_corpus_discover_pool.py`

**Interfaces:**
- Consumes: `Strata`, `census`, `shortfalls` (Tasks 2-3); `candidate_cells` (Task 4); `PoolEntry`/`PoolResult` from `plan_pool.py`.
- Produces: `discover_pool(plans, strata, targets, seed, cover_refiner=None) -> PoolResult`.

Behaviour:
1. Census each block's footprint. Compute `shortfalls` against targets. **Report them and reduce the target to the measured supply** — never loop against an unreachable quota.
2. Redistribute each reduced block's deficit proportionally across blocks with headroom (the controller decision above).
3. Draw candidate cells, classify with `Strata`, and fill quota units.
4. Cells classified `None` are passed to `cover_refiner` — a callable taking cell bboxes and returning a family per cell — only for the cells actually drawn. In production this wraps `label_cover.read_cover_window` (already deadline-guarded by Task 10 of the previous plan); in tests it is a fake.
5. Return a `PoolResult` whose `shortfalls` field names every unfilled unit and why.

- [ ] **Step 1: Write the failing test**

```python
def test_a_block_whose_supply_is_short_is_capped_not_spun_on(monkeypatch):
    """The failure this whole design exists to avoid: looping forever against
    a quota the ground cannot satisfy. southern measured 0.8x."""
    from data.aerial.corpus.discover_pool import discover_pool

    result = discover_pool(plans=_one_block_plan(supply=10),
                           strata=_fake_strata(built_cells=10),
                           targets={"built": 100}, seed=1)
    assert result.shortfalls, "a short block must report, not silently succeed"
    assert len(result.entries) == 10


def test_sampling_is_deterministic_under_seed():
    from data.aerial.corpus.discover_pool import discover_pool

    a = discover_pool(plans=_one_block_plan(supply=50), strata=_fake_strata(50),
                      targets={"built": 20}, seed=3)
    b = discover_pool(plans=_one_block_plan(supply=50), strata=_fake_strata(50),
                      targets={"built": 20}, seed=3)
    assert [e.crop_id for e in a.entries] == [e.crop_id for e in b.entries]


def test_the_refiner_is_called_only_for_undecidable_cells():
    from data.aerial.corpus.discover_pool import discover_pool

    seen = []
    def refiner(bboxes):
        seen.extend(bboxes)
        return ["agriculture"] * len(bboxes)

    discover_pool(plans=_one_block_plan(supply=20),
                  strata=_fake_strata(built_cells=5, undecided_cells=15),
                  targets={"built": 5, "agriculture": 5}, seed=1,
                  cover_refiner=refiner)
    assert 0 < len(seen) <= 15, "refiner must see undecidable cells only"
```

Write `_one_block_plan` and `_fake_strata` as module-level helpers in the test file. `_fake_strata` returns an object with the same `classify_cell` interface as `Strata` — do not load a real raster.

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write the implementation**

- [ ] **Step 4: Run test to verify it passes**

- [ ] **Step 5: Prove the no-spin guard is load-bearing**

Remove the shortfall pre-check, re-run `test_a_block_whose_supply_is_short_is_capped_not_spun_on`, and confirm it hangs or exhausts its draw budget. Restore the guard. Record the evidence in your report — a guard whose test passes without it is worthless, and this branch has caught that twice.

- [ ] **Step 6: Run the full suite and commit**

---

## Task 6: Six quota units

**Files:**
- Modify: `data/aerial/corpus/plan_pool.py:61-64`
- Modify: `data/aerial/corpus/allocate.py:83-91`
- Test: `data/aerial/tests/test_corpus_plan_pool.py`, `data/aerial/tests/test_corpus_allocate.py`

**Interfaces:**
- Produces: `QUOTA_FAMILY_SHARES: dict[str, Fraction]` summing to exactly 1, consumed by `quota_table`.

```python
# Spec D1: the five built families merge into one quota unit. No cheap global
# layer distinguishes suburban from industrial from transport - WorldCover has
# one built class, and SMOD's gradient separates density, not function. Every
# crop still carries its ten-family RemoteCLIP label; only the QUOTA changes.
QUOTA_FAMILY_SHARES = {
    "built": Fraction(36, 100),          # was suburban 12 + dense_urban 8
                                         #   + industrial 7 + transport 5
                                         #   + construction 4
    "agriculture": Fraction(22, 100),
    "forest": Fraction(18, 100),
    "rural_village": Fraction(15, 100),
    "water": Fraction(5, 100),
    "mountain": Fraction(4, 100),
}
```

- [ ] **Step 1: Write the failing test**

```python
def test_quota_shares_sum_to_exactly_one():
    from fractions import Fraction
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES
    assert sum(QUOTA_FAMILY_SHARES.values()) == Fraction(1)


def test_quota_table_covers_every_block_and_family():
    from data.aerial.corpus.allocate import BLOCKS, quota_table
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES

    cells = quota_table(1000, QUOTA_FAMILY_SHARES)
    assert {c.family for c in cells} == set(QUOTA_FAMILY_SHARES)
    assert {c.block for c in cells} == set(BLOCKS)
    assert sum(c.target for c in cells) == 1000
```

- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Write the implementation**
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Run the full suite and commit**

Existing allocate tests may assert ten families. Where one does, update the expectation to the six units — that is the deliberate change, not a weakening. Say in your report which tests you touched and why.

---

## Task 7: Wire it in, and record the amendment

**Files:**
- Modify: `scripts/smoke_build.py` (`build_plans`, and the discovery stage)
- Create: `Sd35l_aerial_dataset_v1.4.md`

- [ ] **Step 1: Add `--national` to smoke_build**

Default off, so every existing invocation and test keeps working. When on, the discovery stage uses `discover_pool` over each product's real footprint instead of `build_plans()`'s hand-placed AOIs. The report gains `discovery_mode` (`"aoi"` or `"national"`), the census per block, the built threshold used, and the redistribution actually applied.

- [ ] **Step 2: Write the V1.4 amendment**

Copy `Sd35l_aerial_dataset_v1.3.md` to `Sd35l_aerial_dataset_v1.4.md`, add a changelog entry at the top in the same voice as the V1.3 entry, and change §7's table to the six quota units. The entry must state: what changed, the measured reason (no cheap global layer separates the built families; OSM covers only 61.8% of EU area with Italy and Spain under 40%; CORINE is credential-gated), and what did NOT change (the ten-family label is still assigned and recorded per crop).

- [ ] **Step 3: Run the full suite and commit**

---

## Task 8: End-to-end at pilot scale

**Files:** none modified — this task measures and reports.

- [ ] **Step 1: Census-only run**

```bash
python scripts/smoke_build.py --national --stop-after discovery --limit 50000 \
  --out /tmp/national_census --seed 20260731
```
Expected: a per-block census and an honest shortfall list, in seconds, with no imagery fetched. Confirm `southern` is reported short and its deficit redistributed.

- [ ] **Step 2: Pool-only run**

```bash
python scripts/smoke_build.py --national --stop-after fetch --limit 2000 \
  --out /tmp/national_2k --seed 20260731
```
Expected: a pool of ~3,400 entries (1.7x overbuild) spanning all four blocks, `pool.json` written. Record wall-clock for the discovery stage.

- [ ] **Step 3: Report**

Write `.superpowers/sdd/national-discovery-report.md`: pool size achieved vs 85,000 target, per-block census, realised family mix, shortfalls, discovery wall-clock, and whether the ~672-crop ceiling is actually gone. State plainly if any target was missed.

- [ ] **Step 4: Commit the measurement**

---

## Self-Review

**Spec coverage:** §1 problem → Tasks 4-5. §2 measurement → Tasks 1-3. D1 six units → Task 6 + Task 7 Step 2. D2 built-fraction-first → Task 2 classification order. D3 footprints from route indexes → Task 4. D4 southern reported before fetching → Task 3 `shortfalls` + Task 5 capping + Task 8 Step 1. D5 bounded/seeded, no spinning → Task 4 draw budget + Task 5 Step 5. D6 existing pool codec → Task 5 returns `PoolResult`. §5 testing → per-task tests, all synthetic. §4 invariants → non-overlap asserted in Task 4; `lattice.py` reused, not replaced.

**Placeholder scan:** none — every code step carries real code; Task 1 Step 3 and Task 5 Step 3 describe behaviour precisely with the interfaces fixed in their Interfaces blocks.

**Type consistency:** `Strata.classify_cell(col, row)` is used identically in Tasks 2, 3 and 5's fake. `census() -> dict[str, int]` keyed by `QUOTA_FAMILIES` plus `"undecided"` in Tasks 3 and 5. `candidate_cells(...) -> tuple[CellRef, ...]` in Tasks 4 and 5. `QUOTA_FAMILY_SHARES` is `dict[str, Fraction]` in Task 6 and consumed by `quota_table` unchanged.

**Known risk:** Task 4's draw-and-reject over a national footprint is the one place a performance problem could hide. The draw budget in Task 4 Step 3 bounds it, and Task 8 Step 2 measures it on real footprints before anything depends on the number.
