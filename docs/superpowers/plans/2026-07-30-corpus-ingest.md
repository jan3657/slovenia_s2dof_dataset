# Corpus Ingest Implementation Plan (Phase 1, ingest half)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the ingest half of the Phase 1 corpus pipeline — lattice, candidate pool, fetch, QC and dedup — so that it emits one Parquet table of `CropCandidate` rows plus one lossless 1024×1024 PNG per surviving crop, which the selection/labelling plan then consumes.

**Architecture:** Seven modules under `data/aerial/corpus/`. `lattice.py` is pure geometry (crop cells, 10 km spatial cells, 20 km split blocks, reversible ids) in the product's own projected CRS. `candidate.py` defines the frozen `CropCandidate` boundary record and its Parquet schema. `attribution.py` derives provider / survey / administrative region without fabricating any of them. `plan_pool.py` enumerates candidate crop cells from `gate.release_ready` products only, deterministically from a seed, under pool-level anti-dominance caps. `fetch.py` turns each pool entry into a native read, an area-downsampled 1.0 m `TargetRead`, a PNG and a re-fetch record, resumably and in parallel. `qc.py` applies parent §9's rejection list as named checks and produces `quality_score`. `dedup.py` groups duplicates geographically then perceptually. `ingest.py` wires them and writes the table.

**Tech Stack:** Python 3.11, numpy 2.3, rasterio 1.4, pyproj 3.7, shapely 2.1, scipy 1.17 (`ndimage` filters), Pillow 12 (PNG), pyarrow 24 / pandas 3 (Parquet), imagehash 4.3 (pHash), pytest.

## Global Constraints

Copied verbatim from the authorities. Every task's requirements implicitly include this section.

- Canonical GSD **1.0 m**; crop size **1024 × 1024**; footprint **1.024 × 1.024 km** (parent §1).
- Accept native GSD **1.0 m or finer, no lower bound**; `native_gsd_m` strictly greater than 0 (parent §4).
- **Area-antialiased downsampling to 1.0 m; never upsample into the corpus** (parent §4). The only guard is `gate._upsample_reason`; do not add a second, weaker one.
- **Non-overlapping crops by default** (parent §4). This plan cuts only non-overlapping crops; the ≤25% overlap allowance is not used.
- **No wholesale native archive.** Every crop carries a re-fetch record: source tile id, native pixel window, overview level, transform, source CRS, `source_file_sha256`, route id (parent §4, §6; design D8). **A crop with no re-fetch record is a bug, not a degraded crop** (design §5 invariant 4).
- **No crop enters the pool from a product that is not `release_ready`** (design §5 invariant 1).
- **Valid mask travels with pixels through every resample**, and a crop whose valid fraction is below `MIN_VALID_FRACTION` (0.5) **is rejected, never padded** (design §5 invariant 3).
- **Every rejection is recorded with its reason** (design §5 invariant 5).
- **Determinism**: given registry + probe records + pool seed, the pool is reproducible (design §5 invariant 6). Lattice, pool and dedup ordering are pure.
- Crops are cut on a **1024 m lattice snapped to multiples of 1024 m in the product's own native projected CRS**; split blocks are 20 km, spatial cells 10 km, likewise snapped (design D1, D2).
- Pool over-build **1.7×** over the shipped target (design D3). Pilot shipped target **50,000 crops**; block shares si_neighbours 20% / eu_rest 30% / naip 35% / southern 15% (design §7.1).
- Pool-level caps (design §7.2): provider ≤ 50% of the block target **except in `naip` and `southern`**, survey ≤ 15%, administrative region ≤ 20%, source tile ≤ 4 crops, spatial cell ≤ 12 crops **but ≤ 30 for `si_neighbours`**.
- **`admin_region` is a sub-national unit — never a country.** The 20% region cap is applied to it, so a country-level value caps a single-country block at 20% of its target and makes the pilot infeasible by construction (SI would be 2,000 against si_neighbours' 10,000; Niedersachsen 3,000 against eu_rest's 15,000). Required unit per country: US state, CH canton, DE Landkreis, AT Bundesland, IT provincia, ES provincia, NL provincie, NZ region, **SI statistical region (NUTS-3, 12 of them)**. Where the source carries no such field, it is derived from the crop centroid by point-in-polygon against an admin boundary layer; where nothing resolves, the crop is refused and counted, never bucketed under its country.
- Pixels ship as **PNG, 8-bit RGB, lossless** (design D7).
- Season is derived only by `data/aerial/acquisition.py`; `"unknown"` is a first-class label and is never replaced by a guess (design §7.4). Ingest records dates and precision; the labelling plan derives season.
- **Watermark detection is not available** (three failed attempts, unresolved — design §6). No QC check may depend on it. `qc.py` records this as an explicit gap in its module docstring and in `QC_GAPS`.
- Unit tests **must not touch the network**. Build synthetic rasters in memory or in `tmp_path`, as `data/aerial/tests/test_raster_wms.py` does.
- Do not weaken any existing test, gate, threshold or licence requirement. Baseline is **413 passing**; run `python -m pytest data/aerial -q` before every commit and confirm the count only rises.
- One commit per task, message given in the task.

## File Structure

| File | Responsibility |
|---|---|
| `data/aerial/corpus/__init__.py` | package marker only |
| `data/aerial/corpus/lattice.py` | crop / spatial-cell / split-block lattices, reversible ids. Pure, no I/O, no network. |
| `data/aerial/corpus/candidate.py` | the `CropCandidate` boundary record, its invariants, its Parquet schema and round-trip |
| `data/aerial/corpus/attribution.py` | provider, survey id, administrative region — resolved or fail-closed, never invented |
| `data/aerial/corpus/boundaries.py` | the two admin boundary layers behind the centroid lookup (Natural Earth, plus BKG Kreise for Germany) |
| `data/aerial/corpus/plan_pool.py` | gate-filtered, seeded, cap-respecting candidate pool |
| `data/aerial/corpus/fetch.py` | one crop: native read → 1.0 m target grid → PNG + re-fetch record; plus the tile-grouped resumable parallel driver |
| `data/aerial/corpus/tile_cache.py` | byte-bounded single-flight LRU of whole-tile reads, and native-window slicing |
| `data/aerial/corpus/qc.py` | parent §9 rejection checks and `quality_score` |
| `data/aerial/corpus/dedup.py` | geographic then perceptual dedup, first-wins survivor |
| `data/aerial/corpus/ingest.py` | end-to-end wiring, writes `candidates.parquet` |
| `data/aerial/gate.py` (modify) | add `selectable_routes` so pool route choice cannot drift from `release_ready` |
| `scripts/fetch_admin_boundaries.py` | download, checksum, normalise and licence-archive the boundary layers |
| `data/aerial/sources/registry.yaml` (modify) | register both boundary layers under `stratification_sources` with their licences |

Test files, one per module: `data/aerial/tests/test_corpus_{lattice,candidate,attribution,plan_pool,fetch,qc,dedup,ingest}.py`, plus additions to `data/aerial/tests/test_gate.py`.

## Task dependency and parallelism

Three chains can run at once. Within a chain, order is mandatory.

- **Chain A (lattice → record → pool → fetch):** 1 → 2 → 5 → 6 → 7. Task 2 imports `lattice.crop_cell_from_id`, so it follows Task 1.
- **Chain B (QC):** 8 → 9. Depends only on `probe/checks.py` and `types.py`, so it is **parallel-safe with everything else**.
- **Chain C (dedup):** 10 → 11. Both import `candidate.CropCandidate`, so the chain starts after Task 2.
- **Tasks 3 and 4 are independent of every other task** and of each other — **parallel-safe**, but Task 5 needs both.
- Task 12 requires all of 1–11.
- **Task 13 (tile grouping + whole-file cache)** requires 6, 7 and 12 — it modifies `fetch.py` and adds one line to `ingest.py`'s report. Independent of chains B and C.
- **Task 14 (admin boundary layer)** requires only Task 3's `attribution` API and Task 12's `ingest.run_ingest` signature. It is otherwise **parallel-safe with everything**, including chain A — but Tasks 5 and 12 pool zero crops for the six sources without a region field until it lands, so run it early if you want a non-empty European pool while developing.

Parallel-safe starting set: **1, 3, 4, 8**. After Task 1: **2**. After Task 2: **5** (once 3 and 4 are done), **10**, and **14** (once 3 is done). After Task 12: **13**.

---

### Task 1: Crop, spatial-cell and split-block lattices (D1, D2)

**Files:**
- Create: `data/aerial/corpus/__init__.py`
- Create: `data/aerial/corpus/lattice.py`
- Test: `data/aerial/tests/test_corpus_lattice.py`

**Interfaces:**
- Consumes: nothing from this plan.
- Produces: `CROP_SIZE_M = 1024.0`, `SPATIAL_CELL_SIZE_M = 10_000.0`, `SPLIT_BLOCK_SIZE_M = 20_000.0`, `LatticeError`, `Cell(crs: str, size_m: float, ix: int, iy: int)`, `cell_for_point(crs, x, y, size_m) -> Cell`, `cell_bbox(cell) -> tuple[float,float,float,float]`, `cell_centre(cell) -> tuple[float,float]`, `cell_id(cell) -> str`, `cell_from_id(s) -> Cell`, `bbox_for_cell_id(s) -> tuple[float,float,float,float]`, `crop_cells_within(crs, bbox) -> list[Cell]`, `spatial_cell_id_for(crs, x, y) -> str`, `split_block_id_for(crs, x, y) -> str`, `crop_id(product_id, cell) -> str`, `crop_cell_from_id(s) -> tuple[str, Cell]`, `crop_bbox_from_id(s) -> tuple[float,float,float,float]`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_lattice.py`:

```python
"""Crop / spatial-cell / split-block lattice tests (design D1, D2).

Pure geometry: no network, no I/O.

    python -m pytest data/aerial/tests/test_corpus_lattice.py -v
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.lattice import (
    CROP_SIZE_M, SPATIAL_CELL_SIZE_M, SPLIT_BLOCK_SIZE_M, Cell, LatticeError,
    bbox_for_cell_id, cell_bbox, cell_centre, cell_for_point, cell_from_id, cell_id,
    crop_bbox_from_id, crop_cell_from_id, crop_cells_within, crop_id,
    spatial_cell_id_for, split_block_id_for,
)


def test_sizes_are_the_spec_values():
    assert CROP_SIZE_M == 1024.0
    assert SPATIAL_CELL_SIZE_M == 10_000.0
    assert SPLIT_BLOCK_SIZE_M == 20_000.0


def test_cell_corners_are_integer_multiples_of_the_cell_size():
    cell = cell_for_point("EPSG:3794", 460_123.5, 100_900.25, CROP_SIZE_M)
    xmin, ymin, xmax, ymax = cell_bbox(cell)
    assert xmin % CROP_SIZE_M == 0.0 and ymin % CROP_SIZE_M == 0.0
    assert xmax - xmin == CROP_SIZE_M and ymax - ymin == CROP_SIZE_M
    assert xmin <= 460_123.5 < xmax and ymin <= 100_900.25 < ymax


def test_cell_for_point_floors_toward_negative_infinity():
    """A negative easting must not round toward zero: EPSG:3794 northings and
    several projected CRSs run negative, and a cell that straddles zero would
    overlap its neighbour."""
    cell = cell_for_point("EPSG:25832", -1.0, -1.0, CROP_SIZE_M)
    assert (cell.ix, cell.iy) == (-1, -1)
    assert cell_bbox(cell) == (-1024.0, -1024.0, 0.0, 0.0)


def test_cell_centre_is_the_middle_of_the_cell():
    cell = Cell("EPSG:3794", CROP_SIZE_M, 449, 97)
    assert cell_centre(cell) == (449 * 1024.0 + 512.0, 97 * 1024.0 + 512.0)


def test_cell_id_round_trips():
    cell = Cell("EPSG:26915", CROP_SIZE_M, -12, 4795)
    cid = cell_id(cell)
    assert cid == "epsg26915_1024_-12_4795"
    assert cell_from_id(cid) == cell
    assert bbox_for_cell_id(cid) == cell_bbox(cell)


def test_cell_id_distinguishes_lattice_sizes_at_the_same_place():
    a = cell_id(cell_for_point("EPSG:3794", 460_000.0, 100_000.0, SPATIAL_CELL_SIZE_M))
    b = cell_id(cell_for_point("EPSG:3794", 460_000.0, 100_000.0, SPLIT_BLOCK_SIZE_M))
    assert a != b
    assert a == "epsg3794_10000_46_10"
    assert b == "epsg3794_20000_23_5"


def test_spatial_and_split_helpers_use_the_right_sizes():
    assert spatial_cell_id_for("EPSG:3794", 460_000.0, 100_000.0) == "epsg3794_10000_46_10"
    assert split_block_id_for("EPSG:3794", 460_000.0, 100_000.0) == "epsg3794_20000_23_5"


def test_crop_cells_within_yields_only_fully_contained_cells():
    """A partially covered cell would produce a crop with a source border,
    which parent §9 rejects — so it is never enumerated in the first place."""
    cells = crop_cells_within("EPSG:3794", (460_000.0, 100_000.0, 463_000.0, 102_100.0))
    boxes = [cell_bbox(c) for c in cells]
    assert boxes  # sanity
    for xmin, ymin, xmax, ymax in boxes:
        assert xmin >= 460_000.0 and ymin >= 100_000.0
        assert xmax <= 463_000.0 and ymax <= 102_100.0


def test_crop_cells_within_covers_an_exactly_aligned_bbox_completely():
    bbox = (0.0, 0.0, 2 * 1024.0, 3 * 1024.0)
    cells = crop_cells_within("EPSG:3794", bbox)
    assert len(cells) == 6
    assert {(c.ix, c.iy) for c in cells} == {(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)}


def test_crop_cells_within_is_deterministically_ordered():
    bbox = (0.0, 0.0, 3 * 1024.0, 2 * 1024.0)
    once = [(c.ix, c.iy) for c in crop_cells_within("EPSG:3794", bbox)]
    assert once == sorted(once)
    assert once == [(c.ix, c.iy) for c in crop_cells_within("EPSG:3794", bbox)]


def test_crop_cells_within_is_empty_when_the_bbox_is_smaller_than_a_cell():
    assert crop_cells_within("EPSG:3794", (0.0, 0.0, 1000.0, 1000.0)) == []


def test_crops_do_not_overlap():
    cells = crop_cells_within("EPSG:3794", (0.0, 0.0, 3 * 1024.0, 3 * 1024.0))
    boxes = [cell_bbox(c) for c in cells]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            overlap_x = min(a[2], b[2]) - max(a[0], b[0])
            overlap_y = min(a[3], b[3]) - max(a[1], b[1])
            assert overlap_x <= 0 or overlap_y <= 0


def test_crop_id_round_trips_to_product_and_cell():
    cell = Cell("EPSG:26915", CROP_SIZE_M, 364, -4795)
    cid = crop_id("naip_visualization", cell)
    assert cid == "naip_visualization__epsg26915__364_-4795"
    assert crop_cell_from_id(cid) == ("naip_visualization", cell)
    assert crop_bbox_from_id(cid) == cell_bbox(cell)


def test_crop_id_refuses_a_cell_that_is_not_the_crop_lattice():
    cell = Cell("EPSG:3794", SPATIAL_CELL_SIZE_M, 46, 10)
    with pytest.raises(LatticeError, match="1024"):
        crop_id("dof050", cell)


def test_crop_id_refuses_a_product_id_that_would_break_the_encoding():
    cell = Cell("EPSG:3794", CROP_SIZE_M, 1, 1)
    with pytest.raises(LatticeError, match="product_id"):
        crop_id("dof__050", cell)
    with pytest.raises(LatticeError, match="product_id"):
        crop_id("DOF/050", cell)


def test_cell_refuses_a_non_epsg_crs():
    with pytest.raises(LatticeError, match="EPSG"):
        Cell("WGS84", CROP_SIZE_M, 0, 0)


def test_cell_refuses_a_non_integral_or_non_positive_size():
    with pytest.raises(LatticeError, match="size_m"):
        Cell("EPSG:3794", 1024.5, 0, 0)
    with pytest.raises(LatticeError, match="size_m"):
        Cell("EPSG:3794", 0.0, 0, 0)


def test_cell_from_id_refuses_malformed_input():
    for bad in ("epsg3794_1024_1", "3794_1024_1_1", "epsg3794_1024_1_1_1", ""):
        with pytest.raises(LatticeError):
            cell_from_id(bad)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_lattice.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/__init__.py` containing exactly:

```python
"""Phase 1 corpus pipeline: lattice, pool, fetch, QC, dedup (design §4)."""
```

Create `data/aerial/corpus/lattice.py`:

```python
"""Crop, spatial-cell and split-block lattices (design D1, D2).

A crop is a 1024 m x 1024 m square whose corners are integer multiples of
1024 m in the NATIVE PROJECTED CRS of the product it comes from. Nothing here
reprojects: reprojection would resample admitted imagery a second time, which
parent §4's "area-antialiased downsampling" does not sanction.

Snapping to the CRS origin makes three properties free:

  * crops within one product never overlap (parent §4 wants non-overlapping
    crops by default);
  * a crop's footprint is recoverable from its id alone, with no global index;
  * the 10 km spatial cell and 20 km split block a crop belongs to are the
    same arithmetic at a different size.

Cross-source overlap - two countries, or two vintages of one country, over the
same ground - is NOT handled here. It is dedup's job (design D4).

Pure functions only: no network, no I/O, no clock.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

CROP_SIZE_M = 1024.0
SPATIAL_CELL_SIZE_M = 10_000.0
SPLIT_BLOCK_SIZE_M = 20_000.0

_CRS_RE = re.compile(r"^EPSG:(\d+)$")
_CELL_ID_RE = re.compile(r"^epsg(\d+)_(\d+)_(-?\d+)_(-?\d+)$")
_PRODUCT_ID_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
_CROP_ID_RE = re.compile(r"^(?P<product>[a-z0-9_]+)__epsg(?P<epsg>\d+)__"
                         r"(?P<ix>-?\d+)_(?P<iy>-?\d+)$")


class LatticeError(ValueError):
    pass


@dataclass(frozen=True)
class Cell:
    """One lattice cell. `size_m` is part of the identity: the same ground
    belongs to a crop cell, a spatial cell and a split block simultaneously,
    and their ids must not collide."""
    crs: str
    size_m: float
    ix: int
    iy: int

    def __post_init__(self) -> None:
        if not _CRS_RE.fullmatch(self.crs):
            raise LatticeError(
                f"crs {self.crs!r} must be of the form 'EPSG:<code>'; the lattice "
                f"is defined in the product's own projected CRS (design D1)")
        if self.size_m <= 0 or self.size_m != int(self.size_m):
            raise LatticeError(
                f"size_m must be a positive whole number of metres, got {self.size_m!r}")


def _epsg(crs: str) -> str:
    m = _CRS_RE.fullmatch(crs)
    if m is None:
        raise LatticeError(f"crs {crs!r} must be of the form 'EPSG:<code>'")
    return m.group(1)


def cell_for_point(crs: str, x: float, y: float, size_m: float) -> Cell:
    """The cell containing (x, y). Floors toward negative infinity, so cells
    tile the plane without a gap or an overlap across the origin."""
    return Cell(crs=crs, size_m=size_m,
                ix=math.floor(x / size_m), iy=math.floor(y / size_m))


def cell_bbox(cell: Cell) -> tuple[float, float, float, float]:
    s = cell.size_m
    return (cell.ix * s, cell.iy * s, (cell.ix + 1) * s, (cell.iy + 1) * s)


def cell_centre(cell: Cell) -> tuple[float, float]:
    s = cell.size_m
    return (cell.ix * s + s / 2.0, cell.iy * s + s / 2.0)


def cell_id(cell: Cell) -> str:
    return f"epsg{_epsg(cell.crs)}_{int(cell.size_m)}_{cell.ix}_{cell.iy}"


def cell_from_id(value: str) -> Cell:
    m = _CELL_ID_RE.fullmatch(value)
    if m is None:
        raise LatticeError(f"{value!r} is not a cell id of the form "
                           f"'epsg<code>_<size_m>_<ix>_<iy>'")
    return Cell(crs=f"EPSG:{m.group(1)}", size_m=float(m.group(2)),
                ix=int(m.group(3)), iy=int(m.group(4)))


def bbox_for_cell_id(value: str) -> tuple[float, float, float, float]:
    return cell_bbox(cell_from_id(value))


def crop_cells_within(crs: str, bbox: tuple[float, float, float, float],
                      *, size_m: float = CROP_SIZE_M) -> list[Cell]:
    """Every cell FULLY CONTAINED in `bbox`, in ascending (ix, iy) order.

    Fully contained, not merely intersecting: a partly covered cell yields a
    crop with a source border, which parent §9 rejects outright. Enumerating
    only whole cells means that rejection never has to happen.
    """
    xmin, ymin, xmax, ymax = bbox
    ix0, ix1 = math.ceil(xmin / size_m), math.floor(xmax / size_m)
    iy0, iy1 = math.ceil(ymin / size_m), math.floor(ymax / size_m)
    return [Cell(crs=crs, size_m=size_m, ix=ix, iy=iy)
            for ix in range(ix0, ix1)
            for iy in range(iy0, iy1)]


def spatial_cell_id_for(crs: str, x: float, y: float) -> str:
    """10 km x 10 km cell id, snapped in the crop's own CRS (design §7.2)."""
    return cell_id(cell_for_point(crs, x, y, SPATIAL_CELL_SIZE_M))


def split_block_id_for(crs: str, x: float, y: float) -> str:
    """20 km x 20 km split block id, snapped in the crop's own CRS (design D2)."""
    return cell_id(cell_for_point(crs, x, y, SPLIT_BLOCK_SIZE_M))


def crop_id(product_id: str, cell: Cell) -> str:
    """Deterministic crop id from (product_id, crs, lattice indices).

    `product_id` must be globally unique across the registry for this to be a
    unique key; `plan_pool.assert_unique_product_ids` enforces that at pool
    construction rather than assuming it here.
    """
    if cell.size_m != CROP_SIZE_M:
        raise LatticeError(
            f"crop ids are only defined on the {int(CROP_SIZE_M)} m crop lattice, "
            f"got size_m={cell.size_m}")
    if not _PRODUCT_ID_RE.fullmatch(product_id):
        raise LatticeError(
            f"product_id {product_id!r} must be lowercase alphanumeric with single "
            f"underscores; a double underscore or a path separator would make the "
            f"crop id ambiguous or unsafe as a filename")
    return f"{product_id}__epsg{_epsg(cell.crs)}__{cell.ix}_{cell.iy}"


def crop_cell_from_id(value: str) -> tuple[str, Cell]:
    m = _CROP_ID_RE.fullmatch(value)
    if m is None:
        raise LatticeError(f"{value!r} is not a crop id of the form "
                           f"'<product_id>__epsg<code>__<ix>_<iy>'")
    return m.group("product"), Cell(crs=f"EPSG:{m.group('epsg')}", size_m=CROP_SIZE_M,
                                    ix=int(m.group("ix")), iy=int(m.group("iy")))


def crop_bbox_from_id(value: str) -> tuple[float, float, float, float]:
    return cell_bbox(crop_cell_from_id(value)[1])
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_lattice.py -q`
Expected: PASS, 18 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `431 passed` (413 baseline + 18).

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/__init__.py data/aerial/corpus/lattice.py \
        data/aerial/tests/test_corpus_lattice.py
git commit -m "corpus: crop, spatial-cell and split-block lattices in the source CRS (D1, D2)"
```

---

### Task 2: The `CropCandidate` boundary record and its Parquet table

This is the interface the selection/labelling plan consumes verbatim. The field list and types below are frozen — do not add, remove or rename a field.

**Files:**
- Create: `data/aerial/corpus/candidate.py`
- Test: `data/aerial/tests/test_corpus_candidate.py`

**Interfaces:**
- Consumes: `data.aerial.types.Provenance`, `ACQUISITION_PRECISIONS`; `data.aerial.grid.resample.MIN_VALID_FRACTION`; `data.aerial.corpus.lattice.crop_cell_from_id`, `cell_bbox`.
- Produces: `BLOCKS`, `QC_STATUSES`, `CandidateError`, `MissingRefetchRecordError`, `CropCandidate` (frozen dataclass, fields exactly as listed), `CANDIDATE_SCHEMA` (`pyarrow.Schema`), `to_table(rows) -> pa.Table`, `write_parquet(rows, path) -> Path`, `read_parquet(path) -> tuple[CropCandidate, ...]`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_candidate.py`:

```python
"""CropCandidate: the ingest -> selection boundary record.

    python -m pytest data/aerial/tests/test_corpus_candidate.py -v
"""
from __future__ import annotations

import dataclasses
from datetime import date

import pyarrow.parquet as pq
import pytest

from data.aerial.corpus.candidate import (
    BLOCKS, CANDIDATE_SCHEMA, CandidateError, CropCandidate,
    MissingRefetchRecordError, read_parquet, to_table, write_parquet,
)
from data.aerial.types import Provenance


def _prov(**over):
    kw = dict(source_id="si_dof", product_id="dof050", route_id="gurs_wms",
              tile_id="D0510", native_window=(0, 0, 2048, 2048), level=None,
              transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0), crs="EPSG:3794",
              source_file_sha256="b" * 64, licence_ref="si_gurs_ccby40@2026-07-29",
              route_rendered=True, delivered_gsd_m=0.5)
    kw.update(over)
    return Provenance(**kw)


def _candidate(**over):
    kw = dict(
        crop_id="dof050__epsg3794__450_98", source_id="si_dof", product_id="dof050",
        route_id="gurs_wms", tile_id="D0510", block="si_neighbours",
        provider="GURS", survey_id="dof050:SI-osrednjeslovenska:2023",
        admin_region="SI-osrednjeslovenska",
        crs="EPSG:3794", bbox=(460_800.0, 100_352.0, 461_824.0, 101_376.0),
        centroid_lonlat=(14.5, 46.05), spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5", geo_identity="a" * 64,
        canonical_crop_hash="c" * 64, native_gsd_m=0.5, delivered_gsd_m=0.5,
        acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
        acquired_precision="day", valid_fraction=1.0, qc_status="pass",
        qc_reasons=(), quality_score=0.82, dedup_group="g1", dedup_survivor=True,
        png_path="crops/si_neighbours/epsg3794_20000_23_5/dof050__epsg3794__450_98.png",
        provenance=_prov(), licence_ref="si_gurs_ccby40@2026-07-29", route_rendered=True)
    kw.update(over)
    return CropCandidate(**kw)


def test_the_field_list_is_exactly_the_agreed_boundary_interface():
    """The selection plan is written against this list. Any drift is a
    breaking change to a frozen interface, so it is pinned by name and order."""
    assert [f.name for f in dataclasses.fields(CropCandidate)] == [
        "crop_id", "source_id", "product_id", "route_id", "tile_id", "block",
        "provider", "survey_id", "admin_region", "crs", "bbox", "centroid_lonlat",
        "spatial_cell_id", "split_block_id", "geo_identity", "canonical_crop_hash",
        "native_gsd_m", "delivered_gsd_m", "acquired_start", "acquired_end",
        "acquired_precision", "valid_fraction", "qc_status", "qc_reasons",
        "quality_score", "dedup_group", "dedup_survivor", "png_path",
        "provenance", "licence_ref", "route_rendered",
    ]


def test_the_parquet_schema_covers_every_field():
    assert [f.name for f in CANDIDATE_SCHEMA] == [
        f.name for f in dataclasses.fields(CropCandidate)]


def test_a_valid_candidate_is_accepted():
    c = _candidate()
    assert c.qc_status == "pass" and c.block in BLOCKS


def test_bbox_must_agree_with_the_crop_id():
    """crop_id encodes the lattice cell; a bbox that disagrees means the row
    was assembled by hand and its footprint cannot be trusted."""
    with pytest.raises(CandidateError, match="bbox"):
        _candidate(bbox=(0.0, 0.0, 1024.0, 1024.0))


def test_crs_must_agree_with_the_crop_id():
    with pytest.raises(CandidateError, match="crs"):
        _candidate(crs="EPSG:25832")


def test_reject_requires_at_least_one_reason():
    with pytest.raises(CandidateError, match="qc_reasons"):
        _candidate(qc_status="reject", qc_reasons=())


def test_pass_forbids_reasons():
    with pytest.raises(CandidateError, match="qc_reasons"):
        _candidate(qc_status="pass", qc_reasons=("cloud",))


def test_unknown_qc_status_is_refused():
    with pytest.raises(CandidateError, match="qc_status"):
        _candidate(qc_status="maybe", qc_reasons=())


def test_unknown_block_is_refused():
    with pytest.raises(CandidateError, match="block"):
        _candidate(block="antarctica")


def test_valid_fraction_below_the_resample_minimum_is_refused():
    """Design §5 invariant 3: such a crop is rejected during fetch and never
    becomes a candidate at all — a row carrying one is a pipeline bug."""
    with pytest.raises(CandidateError, match="valid_fraction"):
        _candidate(valid_fraction=0.4, qc_status="reject", qc_reasons=("missing_pixels",))


def test_native_gsd_coarser_than_one_metre_is_refused():
    with pytest.raises(CandidateError, match="native_gsd_m"):
        _candidate(native_gsd_m=2.0)


def test_upsampling_is_refused():
    """delivered finer than native is only permitted when native is itself
    finer than the 1.0 m admission floor (parent §4)."""
    with pytest.raises(CandidateError, match="upsampl"):
        _candidate(native_gsd_m=1.0, delivered_gsd_m=0.5)


def test_delivered_finer_than_native_is_allowed_below_the_floor():
    c = _candidate(native_gsd_m=0.5, delivered_gsd_m=0.3)
    assert c.delivered_gsd_m == 0.3


def test_a_candidate_without_a_refetch_record_is_a_bug():
    with pytest.raises(MissingRefetchRecordError, match="tile_id"):
        _candidate(provenance=_prov(tile_id=""))
    with pytest.raises(MissingRefetchRecordError, match="licence_ref"):
        _candidate(provenance=_prov(licence_ref=""))
    with pytest.raises(MissingRefetchRecordError, match="native_window"):
        _candidate(provenance=_prov(native_window=(0, 0)))
    with pytest.raises(MissingRefetchRecordError, match="transform"):
        _candidate(provenance=_prov(transform=(1.0, 0.0, 0.0)))


def test_licence_ref_must_be_snapshot_pinned():
    with pytest.raises(CandidateError, match="licence_ref"):
        _candidate(licence_ref="si_gurs_ccby40")


def test_quality_score_must_be_a_unit_interval():
    with pytest.raises(CandidateError, match="quality_score"):
        _candidate(quality_score=1.5)


def test_acquired_precision_must_be_known():
    with pytest.raises(CandidateError, match="acquired_precision"):
        _candidate(acquired_precision="fortnight")


def test_parquet_round_trip_preserves_every_field(tmp_path):
    rows = (_candidate(),
            _candidate(crop_id="dof050__epsg3794__451_98",
                       bbox=(461_824.0, 100_352.0, 462_848.0, 101_376.0),
                       qc_status="reject", qc_reasons=("cloud", "haze"),
                       quality_score=0.0, dedup_survivor=False,
                       acquired_start=None, acquired_end=None,
                       acquired_precision="year",
                       png_path="crops/si_neighbours/epsg3794_20000_23_5/"
                                "dof050__epsg3794__451_98.png"))
    path = write_parquet(rows, tmp_path / "candidates.parquet")
    assert read_parquet(path) == rows


def test_the_written_table_uses_the_declared_schema(tmp_path):
    path = write_parquet((_candidate(),), tmp_path / "c.parquet")
    assert pq.read_table(path).schema.equals(CANDIDATE_SCHEMA)


def test_to_table_row_count_matches_input():
    table = to_table((_candidate(), _candidate(crop_id="dof050__epsg3794__451_98",
                                               bbox=(461_824.0, 100_352.0,
                                                     462_848.0, 101_376.0))))
    assert table.num_rows == 2
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_candidate.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.candidate'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/candidate.py`:

```python
"""The ingest -> selection boundary record (design D7, parent §6).

One row per candidate crop, written as one Parquet table. Ingest fills every
field; the allocator reads them and decides what ships. The dataclass is
frozen and validates on construction, because a row that reaches the allocator
with a footprint that disagrees with its own id, or with no re-fetch record,
is a bug that must surface where it was made rather than in the shipped
corpus.

REJECTED rows are kept, not dropped: design §5 invariant 5 requires every
rejection to carry its reason, and a QC report that only counts survivors
cannot be audited.

Field notes for the two columns whose meaning is not self-evident:

  * `admin_region` is the FIRST-LEVEL SUB-NATIONAL unit the crop falls in -
    US state, CH canton, DE Landkreis, AT Bundesland, IT/ES provincia, NL
    provincie, NZ region, SI statistical region (NUTS-3) - written
    `"<country>-<unit>"`. It is NEVER the country. The allocator caps any one
    region at 20% of a block's target, so a country-level value would cap a
    single-country block at 20% of its own target and make it infeasible by
    construction. `corpus.attribution.admin_region_for` derives it from a
    tile-id decode where the source carries one and from the crop centroid
    against an admin boundary layer otherwise, and raises rather than
    falling back to the country.
  * `survey_id` is programme x admin_region x acquisition year, so one flight
    campaign cannot carry a block.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from data.aerial.corpus.lattice import LatticeError, cell_bbox, crop_cell_from_id
from data.aerial.grid.resample import MIN_VALID_FRACTION
from data.aerial.types import ACQUISITION_PRECISIONS, Provenance

BLOCKS = ("si_neighbours", "eu_rest", "naip", "southern")
QC_STATUSES = ("pass", "reject")

# Parent §4 (V1.3): admission binds on native GSD 1.0 m or finer.
MAX_NATIVE_GSD_M = 1.0
_LICENCE_REF_RE = re.compile(r"^[a-z0-9_]+@\d{4}-\d{2}-\d{2}$")
_BBOX_TOL_M = 1e-6


class CandidateError(ValueError):
    pass


class MissingRefetchRecordError(CandidateError):
    """Parent §4 / design §5 invariant 4: a crop with no re-fetch record is a
    bug, not a degraded crop. It is never downgraded to a rejection."""


@dataclass(frozen=True)
class CropCandidate:
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    geo_identity: str
    canonical_crop_hash: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    valid_fraction: float
    qc_status: str
    qc_reasons: tuple[str, ...]
    quality_score: float
    dedup_group: str
    dedup_survivor: bool
    png_path: str
    provenance: Provenance
    licence_ref: str
    route_rendered: bool

    def __post_init__(self) -> None:
        _validate_refetch_record(self.provenance)

        try:
            _, cell = crop_cell_from_id(self.crop_id)
        except LatticeError as exc:
            raise CandidateError(str(exc)) from exc
        if cell.crs != self.crs:
            raise CandidateError(
                f"crs {self.crs!r} disagrees with crop_id {self.crop_id!r} "
                f"({cell.crs!r}); the lattice is defined in the crop's own CRS")
        expected = cell_bbox(cell)
        if any(abs(a - b) > _BBOX_TOL_M for a, b in zip(self.bbox, expected)):
            raise CandidateError(
                f"bbox {self.bbox} disagrees with the footprint crop_id "
                f"{self.crop_id!r} encodes ({expected})")

        if self.block not in BLOCKS:
            raise CandidateError(f"block {self.block!r} not in {BLOCKS}")
        if self.qc_status not in QC_STATUSES:
            raise CandidateError(f"qc_status {self.qc_status!r} not in {QC_STATUSES}")
        if (self.qc_status == "pass") != (len(self.qc_reasons) == 0):
            raise CandidateError(
                f"qc_reasons must be empty iff qc_status == 'pass'; got status "
                f"{self.qc_status!r} with reasons {self.qc_reasons!r} (design §5 "
                f"invariant 5)")
        if self.acquired_precision not in ACQUISITION_PRECISIONS:
            raise CandidateError(
                f"acquired_precision {self.acquired_precision!r} not in "
                f"{ACQUISITION_PRECISIONS}")
        if not (MIN_VALID_FRACTION <= self.valid_fraction <= 1.0):
            raise CandidateError(
                f"valid_fraction {self.valid_fraction} is outside "
                f"[{MIN_VALID_FRACTION}, 1.0]; a crop below the minimum is rejected "
                f"during fetch and never becomes a candidate (design §5 invariant 3)")
        if not (0.0 < self.native_gsd_m <= MAX_NATIVE_GSD_M):
            raise CandidateError(
                f"native_gsd_m {self.native_gsd_m} must be >0 and <= "
                f"{MAX_NATIVE_GSD_M} m (parent §4)")
        if self.delivered_gsd_m <= 0.0:
            raise CandidateError(f"delivered_gsd_m {self.delivered_gsd_m} must be > 0")
        if (self.delivered_gsd_m < self.native_gsd_m
                and not self.native_gsd_m < MAX_NATIVE_GSD_M):
            raise CandidateError(
                f"delivered_gsd_m {self.delivered_gsd_m} is finer than native_gsd_m "
                f"{self.native_gsd_m}, which is not itself finer than the "
                f"{MAX_NATIVE_GSD_M} m admission floor - upsampling into the corpus "
                f"is not permitted (parent §4)")
        if not (0.0 <= self.quality_score <= 1.0):
            raise CandidateError(
                f"quality_score {self.quality_score} must be in [0.0, 1.0]")
        if not _LICENCE_REF_RE.fullmatch(self.licence_ref):
            raise CandidateError(
                f"licence_ref {self.licence_ref!r} must be "
                f"'<licence_id>@<snapshot YYYY-MM-DD>' (parent §6)")


def _validate_refetch_record(prov: Provenance) -> None:
    """Parent §4's re-fetch record, field by field. `source_file_sha256` is
    permitted to be None: a windowed range read never sees the whole file, and
    tile href + window + transform + level still reconstruct the window. Every
    other field is mandatory."""
    for name in ("source_id", "product_id", "route_id", "tile_id", "crs", "licence_ref"):
        if not getattr(prov, name):
            raise MissingRefetchRecordError(
                f"re-fetch record is missing {name}; a crop with no re-fetch record "
                f"is a bug, not a degraded crop (parent §4, design §5 invariant 4)")
    if len(prov.native_window) != 4:
        raise MissingRefetchRecordError(
            f"re-fetch record native_window must be (col_off, row_off, width, height), "
            f"got {prov.native_window!r}")
    if len(prov.transform) != 6:
        raise MissingRefetchRecordError(
            f"re-fetch record transform must have 6 coefficients, got {prov.transform!r}")


_PROVENANCE_TYPE = pa.struct([
    ("source_id", pa.string()), ("product_id", pa.string()), ("route_id", pa.string()),
    ("tile_id", pa.string()), ("native_window", pa.list_(pa.int64(), 4)),
    ("level", pa.int32()), ("transform", pa.list_(pa.float64(), 6)),
    ("crs", pa.string()), ("source_file_sha256", pa.string()),
    ("licence_ref", pa.string()), ("route_rendered", pa.bool_()),
    ("delivered_gsd_m", pa.float64()),
])

CANDIDATE_SCHEMA = pa.schema([
    ("crop_id", pa.string()), ("source_id", pa.string()), ("product_id", pa.string()),
    ("route_id", pa.string()), ("tile_id", pa.string()), ("block", pa.string()),
    ("provider", pa.string()), ("survey_id", pa.string()), ("admin_region", pa.string()),
    ("crs", pa.string()), ("bbox", pa.list_(pa.float64(), 4)),
    ("centroid_lonlat", pa.list_(pa.float64(), 2)),
    ("spatial_cell_id", pa.string()), ("split_block_id", pa.string()),
    ("geo_identity", pa.string()), ("canonical_crop_hash", pa.string()),
    ("native_gsd_m", pa.float64()), ("delivered_gsd_m", pa.float64()),
    ("acquired_start", pa.date32()), ("acquired_end", pa.date32()),
    ("acquired_precision", pa.string()), ("valid_fraction", pa.float64()),
    ("qc_status", pa.string()), ("qc_reasons", pa.list_(pa.string())),
    ("quality_score", pa.float64()), ("dedup_group", pa.string()),
    ("dedup_survivor", pa.bool_()), ("png_path", pa.string()),
    ("provenance", _PROVENANCE_TYPE), ("licence_ref", pa.string()),
    ("route_rendered", pa.bool_()),
])


def _row(c: CropCandidate) -> dict:
    d = {f.name: getattr(c, f.name) for f in dataclasses.fields(c)}
    d["bbox"] = list(c.bbox)
    d["centroid_lonlat"] = list(c.centroid_lonlat)
    d["qc_reasons"] = list(c.qc_reasons)
    prov = dataclasses.asdict(c.provenance)
    prov["native_window"] = list(c.provenance.native_window)
    prov["transform"] = list(c.provenance.transform)
    d["provenance"] = prov
    return d


def to_table(rows: Sequence[CropCandidate]) -> pa.Table:
    return pa.Table.from_pylist([_row(r) for r in rows], schema=CANDIDATE_SCHEMA)


def write_parquet(rows: Sequence[CropCandidate], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    pq.write_table(to_table(rows), tmp, compression="zstd")
    tmp.replace(path)
    return path


def read_parquet(path: Path) -> tuple[CropCandidate, ...]:
    out: list[CropCandidate] = []
    for row in pq.read_table(path).to_pylist():
        prov = dict(row["provenance"])
        prov["native_window"] = tuple(prov["native_window"])
        prov["transform"] = tuple(prov["transform"])
        out.append(CropCandidate(
            **{**row,
               "bbox": tuple(row["bbox"]),
               "centroid_lonlat": tuple(row["centroid_lonlat"]),
               "qc_reasons": tuple(row["qc_reasons"]),
               "provenance": Provenance(**prov)}))
    return tuple(out)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_candidate.py -q`
Expected: PASS, 20 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass; total rises by 20 from whatever the branch baseline is.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/candidate.py data/aerial/tests/test_corpus_candidate.py
git commit -m "corpus: CropCandidate boundary record and its Parquet table (D7, parent §6)"
```

---

### Task 3: Provider, survey and **sub-national** administrative region

`CropCandidate` carries `provider`, `survey_id` and `admin_region`, and §7.2's anti-dominance caps are computed over them. None of the three exists in `registry.yaml`'s schema, and none may be invented.

**`admin_region` MUST be a sub-national unit. A country-level value is a bug, not a fallback.** The selection plan caps any administrative region at ≤20% of a block's target. At country granularity Slovenia would be capped at 2,000 crops against `si_neighbours`'s 10,000, and Niedersachsen at 3,000 against `eu_rest`'s 15,000 — a cap meant to *spread* coverage would make the pilot infeasible by construction. The required granularity, per country, is the first-level sub-national unit, or the next level down where the first level is too coarse to split the source at all:

| Country | Required unit | Where the value comes from |
|---|---|---|
| US (NAIP) | state | tile-id decode: NAIP item ids begin `<st>_m_` |
| CH (swisstopo) | canton | crop-centroid point-in-polygon (STAC items carry no canton) |
| DE (Niedersachsen) | Landkreis — **not** the Land, which is one unit for the whole source | crop-centroid point-in-polygon |
| AT (Tirol, Styria) | Bundesland | crop-centroid point-in-polygon |
| IT (FVG) | provincia — **not** the region, which is one unit | crop-centroid point-in-polygon |
| ES (PNOA) | provincia — **not** the comunidad autónoma | crop-centroid point-in-polygon |
| NL (PDOK) | provincie | crop-centroid point-in-polygon |
| NZ (LINZ) | region | tile-id decode where the survey name carries it, otherwise centroid |
| SI (GURS DOF) | statistical region (NUTS-3; there are 12) — **not** "Slovenia" | crop-centroid point-in-polygon |

So the centroid point-in-polygon path is the primary mechanism, not a garnish: it is the only one that works for six of the nine sources. This task builds it. When neither a per-source decode nor the boundary layer resolves a unit, `admin_region_for` **raises** — `plan_pool` then records the crop as a refusal (Task 5), which is visible and countable, rather than silently pooling it under a country bucket that would poison the cap.

**Files:**
- Create: `data/aerial/corpus/attribution.py`
- Test: `data/aerial/tests/test_corpus_attribution.py`

**Interfaces:**
- Consumes: `data.aerial.types.SourceTile`.
- Produces: `UnknownProviderError`, `AdminRegionUnresolvedError`, `PROVIDER_BY_SOURCE`, `provider_for(source_id) -> str`, `AdminRegionResolver` (Protocol with `region_for(tile, centroid_lonlat) -> str | None`), `TileIdPatternRegion(pattern)`, `StacPropertyRegion(property_name)`, `CentroidRegion(features, property_name)`, `load_admin_boundaries(path, property_name) -> CentroidRegion`, `REQUIRED_GRANULARITY`, `ADMIN_DECODERS: dict[str, AdminRegionResolver]`, `admin_region_for(source_id, tile, centroid_lonlat, *, country, boundaries: AdminRegionResolver | None = None) -> str`, `survey_id_for(product_id, admin_region, acquired_start) -> str`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_attribution.py`:

```python
"""provider / survey_id / admin_region derivation (design §7.2 caps).

admin_region is SUB-NATIONAL by contract: a country-level value would make
the 20% region cap infeasible for any single-country block. No network: the
boundary polygons are built inline.

    python -m pytest data/aerial/tests/test_corpus_attribution.py -v
"""
from __future__ import annotations

import json
import re
from datetime import date

import pytest

from data.aerial.corpus.attribution import (
    ADMIN_DECODERS, PROVIDER_BY_SOURCE, REQUIRED_GRANULARITY,
    AdminRegionUnresolvedError, CentroidRegion, TileIdPatternRegion,
    UnknownProviderError, admin_region_for, load_admin_boundaries, provider_for,
    survey_id_for,
)
from data.aerial.types import SourceTile


def _tile(tile_id="mn_m_4409415_sw_15_060_20220726", source_id="us_naip",
          product_id="naip_visualization"):
    return SourceTile(source_id=source_id, product_id=product_id, tile_id=tile_id,
                      bbox=(0.0, 0.0, 1024.0, 1024.0), tile_crs="EPSG:26915",
                      native_gsd_m=0.6, acquired_start=date(2022, 7, 26),
                      acquired_end=date(2022, 7, 26), acquired_precision="day",
                      href="https://example.invalid/x.tif")


def _geojson():
    """Two toy 'statistical regions' around the Slovenian crop centroid."""
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "osrednjeslovenska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.0, 45.8], [14.6, 45.8], [14.6, 46.3], [14.0, 46.3], [14.0, 45.8]]]}},
        {"type": "Feature", "properties": {"name": "gorenjska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.6, 45.8], [15.2, 45.8], [15.2, 46.3], [14.6, 46.3], [14.6, 45.8]]]}},
    ]}


# ── provider ──────────────────────────────────────────────────────────────────
def test_provider_is_the_organisation_not_the_source_id():
    assert provider_for("us_naip") == "USDA FSA/APFO"
    assert provider_for("si_dof") == "GURS"
    assert PROVIDER_BY_SOURCE["ch_swisstopo"] == "swisstopo"


def test_an_unregistered_source_fails_closed():
    with pytest.raises(UnknownProviderError, match="cn_unknown"):
        provider_for("cn_unknown")


# ── the granularity contract ──────────────────────────────────────────────────
def test_every_source_declares_the_sub_national_unit_it_must_produce():
    """The cap is only meaningful if the unit is sub-national; the table is
    the machine-readable statement of that, and it must cover every source
    that has a provider."""
    assert set(REQUIRED_GRANULARITY) == set(PROVIDER_BY_SOURCE)
    for source_id, unit in REQUIRED_GRANULARITY.items():
        assert unit not in ("country", "nation", ""), source_id


def test_slovenia_is_recorded_at_statistical_region_not_country():
    assert REQUIRED_GRANULARITY["si_dof"] == "statistical_region"


def test_niedersachsen_is_recorded_at_landkreis_not_land():
    assert REQUIRED_GRANULARITY["de_niedersachsen"] == "landkreis"


# ── decoders ──────────────────────────────────────────────────────────────────
def test_tile_id_pattern_resolver_extracts_the_state():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(), (-94.0, 44.0)) == "mn"


def test_tile_id_pattern_resolver_returns_none_when_it_does_not_match():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(tile_id="something-else"), (-94.0, 44.0)) is None


def test_naip_is_decoded_from_its_tile_id():
    assert admin_region_for("us_naip", _tile(), (-94.0, 44.0), country="US") == "US-MN"


# ── centroid point-in-polygon ─────────────────────────────────────────────────
def test_centroid_resolver_finds_the_containing_region():
    r = CentroidRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (14.3, 46.0)) == "osrednjeslovenska"
    assert r.region_for(_tile(), (14.9, 46.0)) == "gorenjska"


def test_centroid_resolver_returns_none_outside_every_polygon():
    r = CentroidRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (50.0, 50.0)) is None


def test_load_admin_boundaries_reads_a_geojson_file(tmp_path):
    path = tmp_path / "si_nuts3.geojson"
    path.write_text(json.dumps(_geojson()))
    boundaries = load_admin_boundaries(path, property_name="name")
    assert boundaries.region_for(_tile(), (14.3, 46.0)) == "osrednjeslovenska"


def test_slovenia_resolves_to_a_statistical_region_via_the_centroid():
    """SI has no per-tile region metadata, so the centroid is the mechanism -
    and the answer must not be 'SI-SI'."""
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050",
                                           tile_id="D0510"),
                           (14.3, 46.0), country="SI", boundaries=boundaries)
    assert got == "SI-osrednjeslovenska"
    assert got != "SI-SI"


def test_two_slovenian_crops_in_different_regions_are_different_units():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    tile = _tile(source_id="si_dof", product_id="dof050", tile_id="D0510")
    a = admin_region_for("si_dof", tile, (14.3, 46.0), country="SI",
                         boundaries=boundaries)
    b = admin_region_for("si_dof", tile, (14.9, 46.0), country="SI",
                         boundaries=boundaries)
    assert a != b


# ── failure is loud ───────────────────────────────────────────────────────────
def test_an_unresolvable_region_raises_rather_than_falling_back_to_the_country():
    """A country bucket would silently cap a whole block at 20%; the caller
    records a refusal instead (design §7.2)."""
    with pytest.raises(AdminRegionUnresolvedError, match="si_dof"):
        admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050"),
                         (14.3, 46.0), country="SI", boundaries=None)


def test_a_centroid_outside_the_boundary_layer_raises():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    with pytest.raises(AdminRegionUnresolvedError, match="centroid"):
        admin_region_for("si_dof", _tile(source_id="si_dof", product_id="dof050"),
                         (99.0, 9.0), country="SI", boundaries=boundaries)


def test_a_source_with_no_decoder_still_resolves_through_the_centroid():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("ch_swisstopo",
                           _tile(source_id="ch_swisstopo", product_id="swissimage"),
                           (14.9, 46.0), country="CH", boundaries=boundaries)
    assert got == "CH-gorenjska"      # toy polygons; the mechanism is the point


def test_a_decoder_that_misses_falls_through_to_the_centroid_not_the_country():
    boundaries = CentroidRegion(_geojson(), property_name="name")
    got = admin_region_for("us_naip", _tile(tile_id="no-state-here"),
                           (14.3, 46.0), country="US", boundaries=boundaries)
    assert got == "US-osrednjeslovenska"


def test_every_source_with_a_provider_has_a_declared_decoder_or_centroid_entry():
    for source_id in PROVIDER_BY_SOURCE:
        assert source_id in REQUIRED_GRANULARITY
        # ADMIN_DECODERS is optional per source; the centroid layer covers the
        # rest, so the only hard requirement is a declared granularity.
        if source_id in ADMIN_DECODERS:
            assert ADMIN_DECODERS[source_id] is not None


# ── survey ────────────────────────────────────────────────────────────────────
def test_survey_id_is_programme_by_region_by_year():
    assert survey_id_for("naip_visualization", "US-MN", date(2022, 7, 26)) == \
        "naip_visualization:US-MN:2022"


def test_survey_id_of_an_undated_tile_is_a_single_conservative_group():
    assert survey_id_for("naip_visualization", "US-MN", None) == \
        "naip_visualization:US-MN:undated"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_attribution.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.attribution'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/attribution.py`:

```python
"""Provider, survey and SUB-NATIONAL administrative region (design §7.2).

Three anti-dominance caps are computed over values registry.yaml does not
carry: provider <= 50% of the block target, survey <= 15%, administrative
region <= 20%. None may be invented.

    `admin_region` IS SUB-NATIONAL. A COUNTRY-LEVEL VALUE IS A BUG.

At country granularity the 20% region cap makes a single-country block
infeasible by construction: Slovenia would be capped at 2,000 crops against
si_neighbours' 10,000 target, and Niedersachsen at 3,000 against eu_rest's
15,000. The cap exists to force geographic spread INSIDE a country, so the
unit must be the first-level sub-national division - or the next level down
where the first level does not split the source at all:

    us_naip           state                 tile-id decode (`<st>_m_...`)
    si_dof            statistical region    centroid point-in-polygon (NUTS-3;
                                            "Slovenia" is NOT a valid answer)
    ch_swisstopo      canton                centroid point-in-polygon
    at_basemap        Bundesland            centroid point-in-polygon
    de_niedersachsen  Landkreis             centroid point-in-polygon (the Land
                                            is one unit for the whole source)
    es_pnoa           provincia             centroid point-in-polygon (NOT the
                                            comunidad autonoma)
    nl_pdok           provincie             centroid point-in-polygon
    it_fvg            provincia             centroid point-in-polygon (the
                                            region is one unit)
    nz_linz           region                survey-name decode, else centroid

The centroid path is therefore the primary mechanism, not a fallback. When
neither a per-source decode nor the boundary layer resolves a unit,
`admin_region_for` RAISES: the caller records a refusal, which is countable,
instead of pooling the crop under a country bucket that would poison the cap.

The boundary layer itself is caller-supplied data, not code: pass any GeoJSON
FeatureCollection of first-level admin polygons in WGS84 whose licence permits
this use, and name the property that carries the unit name. Nothing is
downloaded here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping, Protocol

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from data.aerial.types import SourceTile


class UnknownProviderError(KeyError):
    pass


class AdminRegionUnresolvedError(ValueError):
    """No sub-national unit could be derived. Never downgraded to a country
    value: see the module docstring."""


# Organisation actually responsible for the imagery, as it must appear in the
# dataset card's attribution. Keyed by registry source id. Wave A ids not yet
# in registry.yaml are listed so adding the registry entry needs no edit here.
PROVIDER_BY_SOURCE: dict[str, str] = {
    "us_naip": "USDA FSA/APFO",
    "si_dof": "GURS",
    "at_basemap": "geoland.at",
    "ch_swisstopo": "swisstopo",
    "nz_linz": "Toitu Te Whenua LINZ",
    "de_niedersachsen": "LGLN Niedersachsen",
    "es_pnoa": "Instituto Geografico Nacional",
    "nl_pdok": "Kadaster / PDOK",
    "it_fvg": "Regione Autonoma Friuli Venezia Giulia",
}

# The unit each source's admin_region must name. Machine-readable so a test
# can assert no source ever drops to country granularity.
REQUIRED_GRANULARITY: dict[str, str] = {
    "us_naip": "state",
    "si_dof": "statistical_region",
    "at_basemap": "bundesland",
    "ch_swisstopo": "canton",
    "nz_linz": "region",
    "de_niedersachsen": "landkreis",
    "es_pnoa": "provincia",
    "nl_pdok": "provincie",
    "it_fvg": "provincia",
}


def provider_for(source_id: str) -> str:
    try:
        return PROVIDER_BY_SOURCE[source_id]
    except KeyError as exc:
        raise UnknownProviderError(
            f"source {source_id!r} has no provider entry; the provider cap "
            f"(design §7.2) is computed over this value and must not be "
            f"guessed - add the organisation to PROVIDER_BY_SOURCE") from exc


class AdminRegionResolver(Protocol):
    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None: ...


@dataclass(frozen=True)
class TileIdPatternRegion:
    """Sub-national unit carried by the tile id. The pattern must expose a
    named group `region`; NAIP item ids begin with the two-letter state code."""
    pattern: re.Pattern

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        m = self.pattern.search(tile.tile_id)
        return m.group("region") if m else None


@dataclass(frozen=True)
class StacPropertyRegion:
    """Sub-national unit carried as a STAC item property, copied onto the tile
    id by the discovery driver as `<region>|<id>`. Present for no Wave A
    source today; declared so a source that gains one needs no new type."""
    property_name: str

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        head, sep, _ = tile.tile_id.partition("|")
        return head if sep else None


class CentroidRegion:
    """Point-in-polygon of the CROP CENTROID against first-level admin
    polygons in WGS84. This is how six of the nine Wave A sources get a
    sub-national unit at all, so it is the primary path, not a fallback."""

    def __init__(self, features: Mapping, property_name: str) -> None:
        feats = list(features["features"])
        self._names = [f["properties"][property_name] for f in feats]
        self._geoms = [shape(f["geometry"]) for f in feats]
        self._tree = STRtree(self._geoms)

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        pt = Point(centroid_lonlat[0], centroid_lonlat[1])
        for idx in self._tree.query(pt):
            if self._geoms[int(idx)].covers(pt):
                return self._names[int(idx)]
        return None


def load_admin_boundaries(path, property_name: str) -> CentroidRegion:
    """Read a GeoJSON FeatureCollection of admin polygons from disk. The
    layer's own licence and provenance are the caller's responsibility and
    belong in the licence manifest alongside the imagery sources."""
    return CentroidRegion(json.loads(Path(path).read_text()), property_name)


# Per-source decodes, where the unit is genuinely carried by the tile itself.
# Everything else resolves through the centroid boundary layer.
ADMIN_DECODERS: dict[str, AdminRegionResolver] = {
    "us_naip": TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_")),
    "nz_linz": TileIdPatternRegion(re.compile(r"^(?P<region>[a-z-]+?)_\d{4}")),
}


def admin_region_for(source_id: str, tile: SourceTile,
                     centroid_lonlat: tuple[float, float], *, country: str,
                     boundaries: AdminRegionResolver | None = None) -> str:
    """`<country>-<sub-national unit>`.

    Tries the source's own decode first, then the centroid boundary layer.
    Raises if neither answers - a country-level value is never produced.
    """
    decoder = ADMIN_DECODERS.get(source_id)
    region = decoder.region_for(tile, centroid_lonlat) if decoder is not None else None
    if not region and boundaries is not None:
        region = boundaries.region_for(tile, centroid_lonlat)
        if not region:
            raise AdminRegionUnresolvedError(
                f"crop centroid {centroid_lonlat} for source {source_id!r} falls "
                f"outside every polygon in the admin boundary layer; "
                f"admin_region must be a {REQUIRED_GRANULARITY.get(source_id, 'sub-national')} "
                f"unit and is never downgraded to the country")
    if not region:
        raise AdminRegionUnresolvedError(
            f"no {REQUIRED_GRANULARITY.get(source_id, 'sub-national')} unit for "
            f"source {source_id!r} tile {tile.tile_id!r}: no tile-id decode matched "
            f"and no admin boundary layer was supplied. A country-level value would "
            f"cap this whole block at 20% (design §7.2), so this is refused")
    return f"{country}-{region.upper() if len(region) <= 3 else region}"


def survey_id_for(product_id: str, admin_region: str,
                  acquired_start: date | None) -> str:
    """Programme x region x year (design §7.2). An undated tile joins one
    'undated' survey per region rather than being spread across guessed
    years, which makes the 15% survey cap bind harder."""
    year = str(acquired_start.year) if acquired_start is not None else "undated"
    return f"{product_id}:{admin_region}:{year}"
```

Casing rule pinned by the tests: a unit of three characters or fewer is upper-cased (NAIP's `mn` -> `US-MN`), longer names keep their source spelling (`SI-osrednjeslovenska`).

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_attribution.py -q`
Expected: PASS, 21 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 21.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/attribution.py data/aerial/tests/test_corpus_attribution.py
git commit -m "corpus: provider, survey and sub-national admin region; country granularity refused"
```

---

### Task 4: `gate.selectable_routes` — one place decides which route ingest may use

`plan_pool` must pick a route to ingest through. Re-deriving "usable and not an upsample" inside `plan_pool` would let it drift from `release_ready`. Add the accessor to the gate instead, and pin it to `release_ready` with a consistency test. Nothing existing is weakened: this is an addition that calls the same two functions `release_ready` already calls.

**Files:**
- Modify: `data/aerial/gate.py` (append after `release_ready`, before `usable_products`)
- Test: `data/aerial/tests/test_gate.py` (append)

**Interfaces:**
- Consumes: existing `legal_gate`, `route_usable`, `_upsample_reason`.
- Produces: `selectable_routes(registry, source, product, probe_store, uses=DEFAULT_USES) -> tuple[AccessRoute, ...]`.

- [ ] **Step 1: Write the failing test**

Append to `data/aerial/tests/test_gate.py`:

```python
# ── selectable routes (the route ingest may actually draw through) ────────────
def test_selectable_routes_is_empty_exactly_when_release_ready_refuses(probed_store):
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert bool(selectable_routes(reg, src, prod, probed_store, DEFAULT_USES)) is True
    assert release_ready(reg, src, prod, probed_store, DEFAULT_USES).ok is True

    denied = _registry(rights=_rights("deny"))
    dsrc, dprod = denied.sources[0], denied.sources[0].products[0]
    assert selectable_routes(denied, dsrc, dprod, probed_store, DEFAULT_USES) == ()
    assert release_ready(denied, dsrc, dprod, probed_store, DEFAULT_USES).ok is False


def test_selectable_routes_drops_an_unprobed_route(tmp_path):
    """No probe record: the route is declared, not measured, so it cannot be
    drawn through."""
    reg = _registry()
    src, prod = reg.sources[0], reg.sources[0].products[0]
    assert selectable_routes(reg, src, prod, ProbeStore(tmp_path), DEFAULT_USES) == ()


def test_selectable_routes_drops_an_upsampling_route(probed_store):
    """native 1.0 m delivered at 0.5 m is fabricated resolution (parent §4)."""
    route = _route(rid="wms")
    route = AccessRoute(id="wms", rendered=True, verification="verified_2026-07-29",
                        delivered_gsd_m=0.5,
                        discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "wms_getmap"})
    prod = _product(routes=[route], native_gsd_m={"min": 1.0, "max": 1.0})
    reg = _registry(product=prod)
    assert selectable_routes(reg, reg.sources[0], prod, probed_store, DEFAULT_USES) == ()


def test_selectable_routes_orders_by_preference_then_id(tmp_path):
    store = ProbeStore(tmp_path)
    for rid in ("wms_a", "wms_b", "wms_c"):
        store.write(ProbeRecord(
            run_id="run_1", source_id="src", product_id="prod", route_id=rid,
            started_utc="2026-07-29T00:00:00Z",
            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
            route_probed=True))
    routes = [_route(rid="wms_c"), _route(rid="wms_a"), _route(rid="wms_b")]
    routes[0] = AccessRoute(**{**routes[0].model_dump(), "preference": 2})
    prod = _product(routes=routes)
    reg = _registry(product=prod)
    got = selectable_routes(reg, reg.sources[0], prod, store, DEFAULT_USES)
    assert [r.id for r in got] == ["wms_a", "wms_b", "wms_c"]


def test_selectable_routes_refuses_an_empty_uses(probed_store):
    """Same hazard legal_gate guards: asking for no rights must not be a way
    to bypass the rights check."""
    reg = _registry()
    assert selectable_routes(reg, reg.sources[0], reg.sources[0].products[0],
                             probed_store, ()) == ()
```

Also extend the existing import at the top of `test_gate.py` from

```python
from data.aerial.gate import (
    DEFAULT_USES, legal_gate, release_ready, route_usable, usable_products,
)
```

to

```python
from data.aerial.gate import (
    DEFAULT_USES, legal_gate, release_ready, route_usable, selectable_routes,
    usable_products,
)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_gate.py -q`
Expected: FAIL — `ImportError: cannot import name 'selectable_routes' from 'data.aerial.gate'`

- [ ] **Step 3: Write the implementation**

Insert into `data/aerial/gate.py`, immediately after `release_ready` and before `usable_products`:

```python
def selectable_routes(registry: Registry, source: Source, product: Product,
                      probe_store: ProbeStore,
                      uses: Sequence[str] = DEFAULT_USES) -> tuple[AccessRoute, ...]:
    """Every route ingest may actually draw through, best preference first.

    Kept in lockstep with `release_ready` by calling the same two checks -
    `route_usable` and `_upsample_reason` - behind the same `legal_gate`,
    rather than re-deriving them at the call site. The invariant, asserted by
    the tests, is `bool(selectable_routes(...)) == release_ready(...).ok`: a
    product the gate refuses offers no route, and a product it approves offers
    at least one.

    Ordering is `(preference, id)`, not registry order: preference is the
    registry's own statement of which route to prefer, and the id tiebreak
    keeps the pool deterministic when two routes share a preference.
    """
    if not legal_gate(registry, product, uses).ok:
        return ()
    ok = [r for r in product.access_routes
          if route_usable(r, probe_store, source.id, product.id).ok
          and _upsample_reason(r, product) is None]
    return tuple(sorted(ok, key=lambda r: (r.preference, r.id)))
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_gate.py -q`
Expected: PASS, existing gate tests plus 5 new.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 5.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/gate.py data/aerial/tests/test_gate.py
git commit -m "gate: selectable_routes, pinned to release_ready by construction"
```

---

### Task 5: `plan_pool.py` — the gate-filtered, seeded, cap-respecting candidate pool (D3)

**Files:**
- Create: `data/aerial/corpus/plan_pool.py`
- Test: `data/aerial/tests/test_corpus_plan_pool.py`

**Interfaces:**
- Consumes: `gate.selectable_routes`, `gate.release_ready`, `gate.DEFAULT_USES`; `lattice.crop_cells_within`, `cell_bbox`, `cell_centre`, `crop_id`, `spatial_cell_id_for`, `split_block_id_for`; `attribution.provider_for`, `admin_region_for`, `survey_id_for`, `UnknownProviderError`, `AdminRegionUnresolvedError`, `CentroidRegion`; `candidate.BLOCKS`; `types.SourceTile`.
- Produces: `PILOT_CROPS = 50_000`, `PILOT_BLOCK_SHARES`, `POOL_OVERBUILD = 1.7`, `pool_targets(...) -> dict[str, int]`, `PoolCaps`, `DEFAULT_POOL_CAPS`, `PoolEntry`, `PoolRefusal`, `PoolResult`, `DuplicateProductIdError`, `assert_unique_product_ids(registry)`, `build_pool(*, registry, probe_store, tiles_by_product, targets, seed, caps=DEFAULT_POOL_CAPS, boundaries=None, uses=DEFAULT_USES) -> PoolResult`.

`PoolEntry` fields (consumed by Task 6): `crop_id, source_id, product_id, route_id, tile_id, block, provider, survey_id, admin_region, crs, bbox, centroid_lonlat, spatial_cell_id, split_block_id, native_gsd_m, delivered_gsd_m, acquired_start, acquired_end, acquired_precision, licence_ref, route_rendered, geometry, declared_bands, href, tile`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_plan_pool.py`:

```python
"""Candidate pool construction (design D3, §7.1, §7.2).

No network: tiles are supplied by the caller, exactly as `build_pool`'s
signature requires.

    python -m pytest data/aerial/tests/test_corpus_plan_pool.py -v
"""
from __future__ import annotations

from collections import Counter
from datetime import date

import pytest

from data.aerial.corpus.attribution import CentroidRegion
from data.aerial.corpus.lattice import CROP_SIZE_M, crop_cell_from_id
from data.aerial.corpus.plan_pool import (
    DEFAULT_POOL_CAPS, PILOT_BLOCK_SHARES, PILOT_CROPS, POOL_OVERBUILD,
    DuplicateProductIdError, PoolCaps, assert_unique_product_ids, build_pool,
    pool_targets,
)
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import SourceTile


def _rights(decision="allow"):
    r = {n: {"decision": decision, "evidence": ["ev_x"], "reviewed_on": "2026-07-29"}
         for n in RIGHTS}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r["redistribute_weights"] = {"decision": "unknown"}
    return r


def _licence(lid="lic", decision="allow"):
    return Licence(id=lid, instrument="Test Licence", spdx=None,
                   snapshot_id=f"{lid}@2026-07-29", source_url="https://x",
                   text_sha256="a" * 64,
                   attribution={"required": True, "string": "(c) Test"},
                   rights=_rights(decision))


def _route(rid="cog", verification="verified_2026-07-29", delivered=0.5):
    return AccessRoute(id=rid, rendered=False, verification=verification,
                       delivered_gsd_m=delivered,
                       discovery={"driver": "stac", "endpoint": "https://x"},
                       transport={"driver": "https", "auth": "none"},
                       raster={"driver": "cog"})


def _product(pid, routes=None):
    return Product(id=pid, geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "deflate", "lossy": False},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "stac_datetime"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=routes or [_route()])


def _registry(sources=None, decision="allow"):
    return Registry(licences={"lic": _licence(decision=decision)},
                    sources=sources or [
                        Source(id="si_dof", name="GURS DOF", block="si_neighbours",
                               countries=["SI"], products=[_product("dof050")])])


def _store(tmp_path, pairs=(("si_dof", "dof050", "cog"),)):
    store = ProbeStore(tmp_path)
    for source_id, product_id, route_id in pairs:
        store.write(ProbeRecord(
            run_id="run_1", source_id=source_id, product_id=product_id,
            route_id=route_id, started_utc="2026-07-29T00:00:00Z",
            checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
            route_probed=True))
    return store


def _tiles(n, *, source_id="si_dof", product_id="dof050", crs="EPSG:3794",
           x0=400_000.0, y0=80_000.0, size_m=20_480.0, day=4):
    """`n` tiles laid out west to east, each an exact multiple of the crop
    lattice so every tile contributes whole crops."""
    out = []
    for i in range(n):
        xmin = x0 + i * size_m
        out.append(SourceTile(
            source_id=source_id, product_id=product_id, tile_id=f"t{i:03d}",
            bbox=(xmin, y0, xmin + size_m, y0 + size_m), tile_crs=crs,
            native_gsd_m=0.5, acquired_start=date(2023, 5, day),
            acquired_end=date(2023, 5, day), acquired_precision="day",
            href=f"https://example.invalid/{i}.tif"))
    return out


def _boundaries():
    """One toy polygon covering every test tile, so the cap arithmetic below
    is about the caps and not about how the toy layer is drawn. Task 3 already
    proves two centroids in different polygons yield different units."""
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "toy"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[-180.0, -85.0], [180.0, -85.0], [180.0, 85.0], [-180.0, 85.0],
              [-180.0, -85.0]]]}}]}, property_name="name")


def _tiny_boundaries():
    """A layer that covers no test tile, so the centroid lookup misses."""
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "elsewhere"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[100.0, 10.0], [101.0, 10.0], [101.0, 11.0], [100.0, 11.0],
              [100.0, 10.0]]]}}]}, property_name="name")


# ── targets ───────────────────────────────────────────────────────────────────
def test_pilot_constants_match_the_design():
    assert PILOT_CROPS == 50_000
    assert POOL_OVERBUILD == 1.7
    assert PILOT_BLOCK_SHARES == {"si_neighbours": 0.20, "eu_rest": 0.30,
                                  "naip": 0.35, "southern": 0.15}


def test_pool_targets_sum_exactly_to_the_overbuilt_total():
    t = pool_targets()
    assert sum(t.values()) == round(PILOT_CROPS * POOL_OVERBUILD) == 85_000


def test_pool_targets_follow_the_block_shares():
    t = pool_targets()
    assert t == {"si_neighbours": 17_000, "eu_rest": 25_500,
                 "naip": 29_750, "southern": 12_750}


def test_pool_targets_use_largest_remainder_so_nothing_is_lost():
    t = pool_targets(total_crops=7, shares={"si_neighbours": 0.2, "eu_rest": 0.3,
                                            "naip": 0.35, "southern": 0.15},
                     overbuild=1.0)
    assert sum(t.values()) == 7


# ── the gate is not optional ──────────────────────────────────────────────────
def test_a_product_that_is_not_release_ready_contributes_no_crops(tmp_path):
    reg = _registry(decision="deny")
    res = build_pool(registry=reg, probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any(r.reason.startswith("not_release_ready") for r in res.refusals)


def test_an_unprobed_product_contributes_no_crops(tmp_path):
    res = build_pool(registry=_registry(), probe_store=ProbeStore(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 100}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any("no probe record" in r.reason for r in res.refusals)


def test_duplicate_product_ids_across_sources_are_refused():
    reg = Registry(
        licences={"lic": _licence()},
        sources=[Source(id="si_dof", name="a", block="si_neighbours",
                        countries=["SI"], products=[_product("dof050")]),
                 Source(id="us_naip", name="b", block="naip",
                        countries=["US"], products=[_product("dof050")])])
    with pytest.raises(DuplicateProductIdError, match="dof050"):
        assert_unique_product_ids(reg)


# ── lattice and metadata ──────────────────────────────────────────────────────
def test_entries_sit_on_the_crop_lattice_in_the_tile_crs(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 20}, seed=7, boundaries=_boundaries())
    assert res.entries
    for e in res.entries:
        product, cell = crop_cell_from_id(e.crop_id)
        assert product == "dof050"
        assert cell.crs == "EPSG:3794" == e.crs
        assert e.bbox[2] - e.bbox[0] == CROP_SIZE_M
        assert e.bbox[0] % CROP_SIZE_M == 0.0 and e.bbox[1] % CROP_SIZE_M == 0.0


def test_entries_carry_provider_survey_region_and_licence(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 4}, seed=7, boundaries=_boundaries())
    e = res.entries[0]
    assert e.provider == "GURS"
    assert e.admin_region == "SI-toy"
    assert e.survey_id == "dof050:SI-toy:2023"
    assert e.licence_ref == "lic@2026-07-29"
    assert e.route_id == "cog" and e.route_rendered is False
    assert e.native_gsd_m == 0.5 and e.delivered_gsd_m == 0.5
    assert e.geometry == "ortho" and e.declared_bands == ("R", "G", "B")


def test_centroid_is_wgs84_longitude_latitude(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 1}, seed=7, boundaries=_boundaries())
    lon, lat = res.entries[0].centroid_lonlat
    assert 13.0 < lon < 17.0 and 45.0 < lat < 47.0


def test_a_tile_in_a_geographic_crs_is_refused_not_reprojected(tmp_path):
    """D1: the lattice lives in a PROJECTED CRS. A degree-based bbox would
    make every metre-snapped id and every km² accounting wrong."""
    tiles = [SourceTile(source_id="si_dof", product_id="dof050", tile_id="geo",
                        bbox=(14.0, 46.0, 14.2, 46.2), tile_crs="EPSG:4326",
                        native_gsd_m=0.5, acquired_start=date(2023, 5, 4),
                        acquired_end=date(2023, 5, 4), acquired_precision="day",
                        href="https://example.invalid/geo.tif")]
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): tiles},
                     targets={"si_neighbours": 10}, seed=7, boundaries=_boundaries())
    assert res.entries == ()
    assert any(r.reason == "tile_crs_not_projected" for r in res.refusals)


def test_a_crop_whose_admin_region_cannot_be_resolved_is_refused_and_counted(tmp_path):
    """A country-level fallback would cap the whole block at 20% (design
    §7.2), so an unresolvable region is a counted refusal instead."""
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 10}, seed=7,
                     boundaries=_tiny_boundaries())
    assert res.entries == ()
    refusal = [r for r in res.refusals if r.reason.startswith("admin_region_unresolved")]
    assert refusal and "361" in refusal[0].reason


# ── caps ──────────────────────────────────────────────────────────────────────
def test_source_tile_cap_is_four(tmp_path):
    assert DEFAULT_POOL_CAPS.source_tile_max == 4
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 1000}, seed=7, boundaries=_boundaries())
    per_tile = Counter(e.tile_id for e in res.entries)
    assert max(per_tile.values()) <= 4
    assert len(res.entries) == 24
    assert res.cap_binds["source_tile"] > 0


def test_spatial_cell_cap_is_thirty_for_si_neighbours(tmp_path):
    assert DEFAULT_POOL_CAPS.spatial_cell_max == 12
    assert DEFAULT_POOL_CAPS.spatial_cell_max_by_block["si_neighbours"] == 30
    caps = PoolCaps(source_tile_max=10_000)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 10_000}, caps=caps, seed=7, boundaries=_boundaries())
    per_cell = Counter(e.spatial_cell_id for e in res.entries)
    assert max(per_cell.values()) <= 30
    assert res.cap_binds["spatial_cell"] > 0


def test_spatial_cell_cap_is_twelve_outside_si_neighbours(tmp_path):
    reg = Registry(licences={"lic": _licence()},
                   sources=[Source(id="us_naip", name="NAIP", block="naip",
                                   countries=["US"],
                                   products=[_product("naip_visualization")])])
    tiles = _tiles(1, source_id="us_naip", product_id="naip_visualization",
                   crs="EPSG:26915", x0=400_000.0, y0=4_800_000.0)
    caps = PoolCaps(source_tile_max=10_000)
    res = build_pool(registry=reg,
                     probe_store=_store(tmp_path, [("us_naip", "naip_visualization",
                                                    "cog")]),
                     tiles_by_product={("us_naip", "naip_visualization"): tiles},
                     targets={"naip": 10_000}, caps=caps, seed=7, boundaries=_boundaries())
    per_cell = Counter(e.spatial_cell_id for e in res.entries)
    assert max(per_cell.values()) <= 12


def test_provider_cap_does_not_apply_to_naip(tmp_path):
    """Parent §3 defines naip as a single programme; a provider cap there
    would make the block infeasible by construction (design §7.2)."""
    assert DEFAULT_POOL_CAPS.provider_exempt_blocks == frozenset({"naip", "southern"})
    reg = Registry(licences={"lic": _licence()},
                   sources=[Source(id="us_naip", name="NAIP", block="naip",
                                   countries=["US"],
                                   products=[_product("naip_visualization")])])
    res = build_pool(registry=reg,
                     probe_store=_store(tmp_path, [("us_naip", "naip_visualization",
                                                    "cog")]),
                     tiles_by_product={("us_naip", "naip_visualization"):
                                       _tiles(40, source_id="us_naip",
                                              product_id="naip_visualization",
                                              crs="EPSG:26915", x0=400_000.0,
                                              y0=4_800_000.0)},
                     targets={"naip": 100}, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 100          # 100 > 50% of the target
    assert res.cap_binds.get("provider", 0) == 0


def test_provider_cap_binds_at_half_the_block_target(tmp_path):
    """Survey and region are relaxed so the provider cap is the one under
    test: with a single source, all 60 tiles share one survey and one region,
    and those tighter caps would otherwise bind first."""
    caps = PoolCaps(survey_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 50           # one provider, capped at 50%
    assert res.cap_binds["provider"] > 0
    assert res.shortfalls["si_neighbours"] == 50


def test_survey_cap_binds_at_fifteen_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 15
    assert res.cap_binds["survey"] > 0


def test_admin_region_cap_binds_at_twenty_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, survey_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7, boundaries=_boundaries())
    assert len(res.entries) == 20
    assert res.cap_binds["admin_region"] > 0


def test_shortfall_names_every_underfilled_block(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 500, "naip": 200}, seed=7, boundaries=_boundaries())
    assert res.shortfalls["naip"] == 200
    assert res.shortfalls["si_neighbours"] > 0


# ── determinism ───────────────────────────────────────────────────────────────
def test_the_same_seed_gives_the_same_pool(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, boundaries=_boundaries(), **kw)
    b = build_pool(seed=11, boundaries=_boundaries(), **kw)
    assert [e.crop_id for e in a.entries] == [e.crop_id for e in b.entries]


def test_a_different_seed_gives_a_different_spread_under_the_same_caps(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, boundaries=_boundaries(), **kw)
    b = build_pool(seed=12, boundaries=_boundaries(), **kw)
    assert {e.crop_id for e in a.entries} != {e.crop_id for e in b.entries}
    assert len(a.entries) == len(b.entries)


def test_entries_are_unique(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 24}, seed=7, boundaries=_boundaries())
    ids = [e.crop_id for e in res.entries]
    assert len(ids) == len(set(ids))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_plan_pool.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.plan_pool'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/plan_pool.py`:

```python
"""Candidate pool construction (design D3, §7.1, §7.2).

The pool is over-built 1.7x against the shipped target, because QC rejection,
dedup and the split buffer all remove candidates AFTER they are labelled. It
is built deterministically from a seed, and it is built UNDER the §7.2
anti-dominance caps, so the allocator is never handed a pool that already
violates them.

Which caps apply here, and why:

  * Count caps (source tile <= 4, spatial cell <= 12, or <= 30 for
    si_neighbours) are applied at their EXACT §7.2 bound, not scaled by the
    over-build. Over-building buys BREADTH - more distinct tiles and cells -
    not more crops from the same tile. Scaling these would hand the allocator
    a pool that violates the cap it is supposed to enforce.
  * Fraction caps (provider <= 50%, survey <= 15%, region <= 20%) are applied
    as the same fractions of the POOL block target. Fractions scale, so a pool
    respecting them leaves the allocator a feasible region.
  * The 2 km minimum separation between selected crop centres is NOT applied
    here. It constrains which crops are SELECTED; applying it to the pool
    would delete the alternates the allocator needs when a cap binds.

Nothing enters the pool from a product `gate.release_ready` refuses (design §5
invariant 1), and the route drawn through is whichever `gate.selectable_routes`
prefers - the gate's own accessor, so pool and gate cannot drift apart.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Sequence

from pyproj import CRS
from rasterio.warp import transform_bounds

from data.aerial.corpus.attribution import (
    AdminRegionUnresolvedError, UnknownProviderError, admin_region_for,
    provider_for, survey_id_for,
)
from data.aerial.corpus.lattice import (
    cell_bbox, cell_centre, crop_cells_within, crop_id, spatial_cell_id_for,
    split_block_id_for,
)
from data.aerial.gate import DEFAULT_USES, release_ready, selectable_routes
from data.aerial.sources.schema import Registry
from data.aerial.types import SourceTile

PILOT_CROPS = 50_000
PILOT_BLOCK_SHARES: dict[str, float] = {
    "si_neighbours": 0.20, "eu_rest": 0.30, "naip": 0.35, "southern": 0.15}
POOL_OVERBUILD = 1.7


class DuplicateProductIdError(ValueError):
    pass


def assert_unique_product_ids(registry: Registry) -> None:
    """`crop_id` is (product_id, crs, lattice indices). The registry only
    enforces product-id uniqueness WITHIN a source, so two sources declaring
    the same product id would mint colliding crop ids for the same ground in
    the same CRS. Refuse rather than silently merge two programmes."""
    seen: dict[str, str] = {}
    for src in registry.sources:
        for prod in src.products:
            if prod.id in seen:
                raise DuplicateProductIdError(
                    f"product id {prod.id!r} is declared by both {seen[prod.id]!r} "
                    f"and {src.id!r}; crop ids are keyed on product id and would "
                    f"collide")
            seen[prod.id] = src.id


def pool_targets(total_crops: int = PILOT_CROPS,
                 shares: Mapping[str, float] = None,
                 overbuild: float = POOL_OVERBUILD) -> dict[str, int]:
    """Per-block pool sizes, apportioned by largest remainder so they sum
    exactly to `round(total_crops * overbuild)`."""
    shares = dict(PILOT_BLOCK_SHARES if shares is None else shares)
    total = round(total_crops * overbuild)
    exact = {b: total * s for b, s in shares.items()}
    out = {b: int(math.floor(v)) for b, v in exact.items()}
    remainder = total - sum(out.values())
    order = sorted(shares, key=lambda b: (-(exact[b] - math.floor(exact[b])), b))
    for b in order[:remainder]:
        out[b] += 1
    return out


@dataclass(frozen=True)
class PoolCaps:
    provider_fraction: float = 0.50
    provider_exempt_blocks: frozenset[str] = frozenset({"naip", "southern"})
    survey_fraction: float = 0.15
    admin_region_fraction: float = 0.20
    source_tile_max: int = 4
    spatial_cell_max: int = 12
    spatial_cell_max_by_block: Mapping[str, int] = field(
        default_factory=lambda: {"si_neighbours": 30})

    def spatial_cell_cap(self, block: str) -> int:
        return self.spatial_cell_max_by_block.get(block, self.spatial_cell_max)


DEFAULT_POOL_CAPS = PoolCaps()


@dataclass(frozen=True)
class PoolEntry:
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    licence_ref: str
    route_rendered: bool
    geometry: str
    declared_bands: tuple[str, ...]
    href: str
    tile: SourceTile


@dataclass(frozen=True)
class PoolRefusal:
    source_id: str
    product_id: str
    reason: str


@dataclass(frozen=True)
class PoolResult:
    entries: tuple[PoolEntry, ...]
    refusals: tuple[PoolRefusal, ...]
    cap_binds: Mapping[str, int]
    shortfalls: Mapping[str, int]


def _order_key(seed: int, crop_id_value: str) -> str:
    """A stable pseudo-random order. Seeded, so the pool is reproducible;
    hashed, so products and tiles interleave instead of one product filling a
    block before the next is reached."""
    return hashlib.blake2b(f"{seed}|{crop_id_value}".encode(),
                           digest_size=16).hexdigest()


def _candidates_for_product(src, prod, route, tiles, refusals,
                            boundaries) -> list[PoolEntry]:
    out: list[PoolEntry] = []
    country = src.countries[0] if src.countries else "XX"
    try:
        provider = provider_for(src.id)
    except UnknownProviderError as exc:
        refusals.append(PoolRefusal(src.id, prod.id, f"unknown_provider: {exc}"))
        return out
    unresolved_region = 0
    for tile in tiles:
        if not CRS.from_user_input(tile.tile_crs).is_projected:
            refusals.append(PoolRefusal(src.id, prod.id, "tile_crs_not_projected"))
            continue
        for cell in crop_cells_within(tile.tile_crs, tile.bbox):
            bbox = cell_bbox(cell)
            cx, cy = cell_centre(cell)
            lon_min, lat_min, lon_max, lat_max = transform_bounds(
                tile.tile_crs, "EPSG:4326", *bbox)
            centroid = ((lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0)
            try:
                admin_region = admin_region_for(src.id, tile, centroid,
                                                country=country,
                                                boundaries=boundaries)
            except AdminRegionUnresolvedError:
                # A country-level fallback would cap the whole block at 20%
                # (design §7.2). Drop the crop and count it instead; the
                # refusal below names the total so an unusable boundary layer
                # is impossible to miss.
                unresolved_region += 1
                continue
            out.append(PoolEntry(
                crop_id=crop_id(prod.id, cell),
                source_id=src.id, product_id=prod.id, route_id=route.id,
                tile_id=tile.tile_id, block=src.block, provider=provider,
                survey_id=survey_id_for(prod.id, admin_region, tile.acquired_start),
                admin_region=admin_region, crs=tile.tile_crs, bbox=bbox,
                centroid_lonlat=centroid,
                spatial_cell_id=spatial_cell_id_for(tile.tile_crs, cx, cy),
                split_block_id=split_block_id_for(tile.tile_crs, cx, cy),
                native_gsd_m=tile.native_gsd_m, delivered_gsd_m=route.delivered_gsd_m,
                acquired_start=tile.acquired_start, acquired_end=tile.acquired_end,
                acquired_precision=tile.acquired_precision,
                licence_ref=prod.licence, route_rendered=route.rendered,
                geometry=prod.geometry, declared_bands=tuple(prod.bands),
                href=tile.href, tile=tile))
    if unresolved_region:
        refusals.append(PoolRefusal(
            src.id, prod.id,
            f"admin_region_unresolved: {unresolved_region} crop(s) had no "
            f"sub-national administrative unit; a country-level value would cap "
            f"this block at 20% of its target (design §7.2), so they are refused"))
    return out


def build_pool(*, registry: Registry, probe_store, tiles_by_product,
               targets: Mapping[str, int], seed: int,
               caps: PoolCaps = DEFAULT_POOL_CAPS,
               boundaries=None,
               uses: Sequence[str] = DEFAULT_USES) -> PoolResult:
    """Enumerate candidate crops, deterministically, under the pool caps.

    `tiles_by_product` maps `(source_id, product_id)` to the discovered
    `SourceTile`s for that product. Discovery is the caller's job: it is the
    only part that touches the network, and keeping it out of here is what
    lets the pool be tested offline and replayed byte-for-byte from a stored
    tile list.

    `boundaries` is a `corpus.attribution.CentroidRegion` over first-level
    sub-national admin polygons. Six of the nine Wave A sources carry no
    region field at all, so without it every one of their crops is refused -
    which is the intended behaviour, not a crash, because the alternative is
    a country-level `admin_region` that caps a single-country block at 20%
    of its own target.
    """
    assert_unique_product_ids(registry)
    refusals: list[PoolRefusal] = []
    candidates: list[PoolEntry] = []

    for src in registry.sources:
        for prod in src.products:
            verdict = release_ready(registry, src, prod, probe_store, uses)
            if not verdict.ok:
                refusals.append(PoolRefusal(
                    src.id, prod.id, "not_release_ready: " + "; ".join(verdict.reasons)))
                continue
            routes = selectable_routes(registry, src, prod, probe_store, uses)
            if not routes:
                refusals.append(PoolRefusal(src.id, prod.id, "no_selectable_route"))
                continue
            tiles = list(tiles_by_product.get((src.id, prod.id), ()))
            if not tiles:
                refusals.append(PoolRefusal(src.id, prod.id, "no_tiles_discovered"))
                continue
            candidates.extend(_candidates_for_product(
                src, prod, routes[0], tiles, refusals, boundaries))

    candidates.sort(key=lambda e: (_order_key(seed, e.crop_id), e.crop_id))

    accepted: list[PoolEntry] = []
    per_block: dict[str, int] = {b: 0 for b in targets}
    by_provider: dict[tuple[str, str], int] = {}
    by_survey: dict[tuple[str, str], int] = {}
    by_region: dict[tuple[str, str], int] = {}
    by_tile: dict[tuple[str, str], int] = {}
    by_cell: dict[tuple[str, str], int] = {}
    cap_binds: dict[str, int] = {"provider": 0, "survey": 0, "admin_region": 0,
                                 "source_tile": 0, "spatial_cell": 0}

    for e in candidates:
        target = targets.get(e.block)
        if target is None or per_block[e.block] >= target:
            continue
        if by_tile.get((e.block, e.tile_id), 0) >= caps.source_tile_max:
            cap_binds["source_tile"] += 1
            continue
        if by_cell.get((e.block, e.spatial_cell_id), 0) >= caps.spatial_cell_cap(e.block):
            cap_binds["spatial_cell"] += 1
            continue
        if (e.block not in caps.provider_exempt_blocks
                and by_provider.get((e.block, e.provider), 0)
                >= math.floor(caps.provider_fraction * target)):
            cap_binds["provider"] += 1
            continue
        if (by_survey.get((e.block, e.survey_id), 0)
                >= math.floor(caps.survey_fraction * target)):
            cap_binds["survey"] += 1
            continue
        if (by_region.get((e.block, e.admin_region), 0)
                >= math.floor(caps.admin_region_fraction * target)):
            cap_binds["admin_region"] += 1
            continue

        accepted.append(e)
        per_block[e.block] += 1
        for book, key in ((by_provider, e.provider), (by_survey, e.survey_id),
                          (by_region, e.admin_region), (by_tile, e.tile_id),
                          (by_cell, e.spatial_cell_id)):
            book[(e.block, key)] = book.get((e.block, key), 0) + 1

    shortfalls = {b: t - per_block.get(b, 0) for b, t in targets.items()
                  if t - per_block.get(b, 0) > 0}
    return PoolResult(entries=tuple(accepted), refusals=tuple(refusals),
                      cap_binds=cap_binds, shortfalls=shortfalls)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_plan_pool.py -q`
Expected: PASS, 22 passed.

If `test_source_tile_cap_is_four` reports fewer than 24 entries, the cause is the survey/region cap binding first (all six tiles share one survey when their dates match). The fixture gives every tile the same date deliberately; with `targets={"si_neighbours": 1000}` the fraction caps are 500/150/200 and cannot bind before 24. Do not relax a cap to make a test pass — re-read the arithmetic.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 22.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/plan_pool.py data/aerial/tests/test_corpus_plan_pool.py
git commit -m "corpus: deterministic candidate pool behind the release gate, under §7.2 caps (D3)"
```

---

### Task 6: `fetch.py` — one crop: native read → 1.0 m grid → PNG + re-fetch record

**Files:**
- Create: `data/aerial/corpus/fetch.py`
- Test: `data/aerial/tests/test_corpus_fetch.py`

**Interfaces:**
- Consumes: `plan_pool.PoolEntry`; `types.NativeRequest`, `NativeRead`, `Provenance`, `Radiometry`; `grid.resample.grid_for_bbox`, `to_target_grid`, `MIN_VALID_FRACTION`, `ResampleError`; `identity.canonical_crop_hash`, `geo_identity`; `drivers.raster.footprint.split_footprint`, `FootprintBandError`; `candidate.CropCandidate`, `MissingRefetchRecordError`, `_validate_refetch_record`.
- Produces: `TARGET_GSD_M = 1.0`, `CROP_PX = 1024`, `FETCH_REJECT_REASONS`, `MissingRgbBandsError`, `IngestRecord` (with `.to_candidate(...)`), `FetchOutcome`, `crop_png_path(entry) -> str`, `valid_mask_path(record_or_entry) -> str`, `rgb_from(pixels, band_order) -> np.ndarray`, `fetch_crop(entry, *, raster, transport, out_root) -> FetchOutcome`, `write_ingest_record`, `read_ingest_record`, `load_records(out_root) -> tuple[IngestRecord, ...]`, `load_rgb(out_root, record) -> np.ndarray`, `load_valid_mask(out_root, record) -> np.ndarray`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_fetch.py`:

```python
"""Single-crop ingest: read -> 1 m -> PNG -> re-fetch record.

Rasters are real GeoTIFFs written into tmp_path and read through CogRaster
with a stub transport, so nothing touches the network.

    python -m pytest data/aerial/tests/test_corpus_fetch.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.transform import from_origin

from data.aerial.corpus.fetch import (
    CROP_PX, TARGET_GSD_M, IngestRecord, crop_png_path, fetch_crop, load_records,
    load_rgb, load_valid_mask, read_ingest_record, rgb_from, valid_mask_path,
)
from data.aerial.corpus.plan_pool import PoolEntry
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.types import SourceTile

CRS = "EPSG:3794"
BBOX = (460_800.0, 100_352.0, 461_824.0, 101_376.0)   # crop cell ix=450, iy=98
CROP_ID = "dof050__epsg3794__450_98"


class _LocalTransport:
    """open_path returns a local file; CogRaster does the rest."""
    name = "local"

    def __init__(self):
        self.calls = 0

    def open_path(self, href):
        self.calls += 1
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise AssertionError("fetch must not use byte-range GET for a COG route")


def _write_tif(path, array, *, gsd=0.5, nodata=None, dtype="uint8"):
    h, w, c = array.shape
    with rasterio.open(path, "w", driver="GTiff", height=h, width=w, count=c,
                       dtype=dtype, crs=CRS, nodata=nodata,
                       transform=from_origin(BBOX[0], BBOX[3], gsd, gsd)) as dst:
        for b in range(c):
            dst.write(array[:, :, b], b + 1)
    return str(path)


def _checkerboard(n=2048, bands=3):
    a = np.zeros((n, n, bands), np.uint8)
    a[0::2, 0::2, :] = 100
    a[1::2, 1::2, :] = 100
    return a


def _entry(href, *, tile_id="t000", declared_bands=("R", "G", "B"), native_gsd_m=0.5,
           delivered_gsd_m=0.5, block="si_neighbours"):
    tile = SourceTile(source_id="si_dof", product_id="dof050", tile_id=tile_id,
                      bbox=BBOX, tile_crs=CRS, native_gsd_m=native_gsd_m,
                      acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                      acquired_precision="day", href=href)
    return PoolEntry(
        crop_id=CROP_ID, source_id="si_dof", product_id="dof050", route_id="gurs_cog",
        tile_id=tile_id, block=block, provider="GURS",
        survey_id="dof050:SI-osrednjeslovenska:2023",
        admin_region="SI-osrednjeslovenska", crs=CRS, bbox=BBOX, centroid_lonlat=(14.5, 46.05),
        spatial_cell_id="epsg3794_10000_46_10", split_block_id="epsg3794_20000_23_5",
        native_gsd_m=native_gsd_m, delivered_gsd_m=delivered_gsd_m,
        acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
        acquired_precision="day", licence_ref="si_gurs_ccby40@2026-07-29",
        route_rendered=False, geometry="ortho", declared_bands=declared_bands,
        href=href, tile=tile)


def test_png_path_is_scoped_by_block_and_split_block():
    e = _entry("x")
    assert crop_png_path(e) == (
        "crops/si_neighbours/epsg3794_20000_23_5/dof050__epsg3794__450_98.png")


def test_rgb_from_selects_the_declared_channels():
    px = np.zeros((2, 2, 4), np.uint8)
    px[..., 0], px[..., 1], px[..., 2], px[..., 3] = 1, 2, 3, 4
    out = rgb_from(px, ("R", "G", "B", "N"))
    assert out.shape == (2, 2, 3)
    assert (out[..., 0] == 1).all() and (out[..., 2] == 3).all()


def test_fetch_writes_a_1024_square_png_at_one_metre(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "written", out.reason
    png = tmp_path / "corpus" / out.record.png_path
    with Image.open(png) as im:
        assert im.size == (CROP_PX, CROP_PX)
        assert im.mode == "RGB"
        assert im.format == "PNG"
    assert out.record.valid_fraction == 1.0


def test_fetch_area_averages_rather_than_subsampling(tmp_path):
    """0.5 m checkerboard of 0 and 100 must become a flat 50 at 1.0 m. A
    nearest-neighbour resample would give 0 or 100 (parent §4)."""
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    arr = np.asarray(Image.open(tmp_path / "corpus" / out.record.png_path))
    assert abs(int(arr[512, 512, 0]) - 50) <= 1
    assert arr.std() < 2.0


def test_fetch_records_the_full_refetch_record(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    p = out.record.provenance
    assert p.source_id == "si_dof" and p.product_id == "dof050"
    assert p.route_id == "gurs_cog" and p.tile_id == "t000"
    assert p.licence_ref == "si_gurs_ccby40@2026-07-29"
    assert p.route_rendered is False
    assert p.crs == CRS
    assert len(p.native_window) == 4 and len(p.transform) == 6
    assert p.delivered_gsd_m == 0.5


def test_fetch_records_both_identity_hashes(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert len(out.record.canonical_crop_hash) == 64
    assert len(out.record.geo_identity) == 64


def test_a_crop_below_the_valid_fraction_minimum_is_rejected_with_a_reason(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0                    # 73% of the frame is nodata
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "rejected"
    assert out.reason == "valid_fraction_below_minimum"
    assert out.record is None


def test_a_rejected_crop_is_never_padded_onto_disk(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    root = tmp_path / "corpus"
    fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
               out_root=root)
    assert not (root / crop_png_path(_entry(href))).exists()
    reject = (root / crop_png_path(_entry(href))).with_name(
        f"{CROP_ID}.reject.json")
    assert reject.exists()


def test_a_footprint_band_drives_valid_and_is_not_read_as_nir(tmp_path):
    a = np.zeros((2048, 2048, 4), np.uint8)
    a[..., :3] = 100
    a[..., 3] = 255
    a[:256, :, 3] = 0                     # 12.5% off-footprint
    href = _write_tif(tmp_path / "src.tif", a)
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "written", out.reason
    assert 0.85 < out.record.valid_fraction < 0.90


def test_a_non_eight_bit_product_is_rejected_not_rescaled(tmp_path):
    """Parent §5 forbids dataset-level radiometric harmonisation; silently
    rescaling 16-bit into 8-bit would be exactly that."""
    a = (np.ones((2048, 2048, 3), np.uint16) * 1000)
    href = _write_tif(tmp_path / "src16.tif", a, dtype="uint16")
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "unsupported_bit_depth"


def test_fetch_is_resumable_and_does_not_re_read(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    t = _LocalTransport()
    root = tmp_path / "corpus"
    first = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    calls_after_first = t.calls
    second = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    assert first.status == "written" and second.status == "skipped"
    assert t.calls == calls_after_first
    assert second.record == first.record


def test_a_rejection_is_also_resumable(tmp_path):
    a = _checkerboard()
    a[:1500, :, :] = 0
    href = _write_tif(tmp_path / "src.tif", a, nodata=0)
    t = _LocalTransport()
    root = tmp_path / "corpus"
    fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    calls = t.calls
    again = fetch_crop(_entry(href), raster=CogRaster(), transport=t, out_root=root)
    assert again.status == "skipped" and again.reason == "valid_fraction_below_minimum"
    assert t.calls == calls


def test_the_sidecar_round_trips(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    sidecar = (root / out.record.png_path).with_suffix(".json")
    assert read_ingest_record(sidecar) == out.record
    assert load_records(root) == (out.record,)


def test_ingest_record_becomes_a_candidate_once_qc_and_dedup_have_run(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=tmp_path / "corpus")
    c = out.record.to_candidate(qc_status="pass", qc_reasons=(), quality_score=0.7,
                                dedup_group="g", dedup_survivor=True)
    assert c.crop_id == CROP_ID and c.qc_status == "pass"
    assert c.provenance == out.record.provenance
    assert c.bbox == BBOX and c.crs == CRS


def test_a_driver_failure_is_recorded_not_raised(tmp_path):
    class _Boom:
        name = "boom"

        def read_native(self, req, *, transport):
            raise OSError("connection reset")

    out = fetch_crop(_entry("nowhere.tif"), raster=_Boom(),
                     transport=_LocalTransport(), out_root=tmp_path / "corpus")
    assert out.status == "rejected" and out.reason == "read_failed"
    assert "connection reset" in out.detail


def test_a_fully_valid_crop_writes_no_mask_sidecar(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    assert not (root / valid_mask_path(out.record)).exists()
    assert load_valid_mask(root, out.record).all()


def test_a_partly_covered_crop_round_trips_its_valid_mask(tmp_path):
    """QC's missing-pixel and source-border checks need the mask, and an RGB
    PNG cannot carry it."""
    a = np.zeros((2048, 2048, 4), np.uint8)
    a[..., :3] = 100
    a[..., 3] = 255
    a[:256, :, 3] = 0
    href = _write_tif(tmp_path / "src.tif", a)
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    mask = load_valid_mask(root, out.record)
    assert mask.shape == (CROP_PX, CROP_PX)
    assert not mask[:120, :].any()
    assert mask[200:, :].all()
    assert abs(float(mask.mean()) - out.record.valid_fraction) < 1e-6


def test_load_rgb_returns_the_written_pixels(tmp_path):
    href = _write_tif(tmp_path / "src.tif", _checkerboard())
    root = tmp_path / "corpus"
    out = fetch_crop(_entry(href), raster=CogRaster(), transport=_LocalTransport(),
                     out_root=root)
    arr = load_rgb(root, out.record)
    assert arr.shape == (CROP_PX, CROP_PX, 3) and arr.dtype == np.uint8


def test_target_grid_constants_are_the_operating_point():
    assert TARGET_GSD_M == 1.0 and CROP_PX == 1024
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_fetch.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.fetch'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/fetch.py`:

```python
"""Crop ingest: native read -> 1.0 m target grid -> lossless PNG (design D1, D8).

Three rules shape this module.

  * NEVER UPSAMPLE. `to_target_grid` refuses a read coarser than the target,
    and that refusal is recorded as a rejection rather than swallowed.
  * THE VALID MASK TRAVELS WITH THE PIXELS. The footprint band (if any) folds
    into it before resampling, and a crop whose valid fraction falls below
    `MIN_VALID_FRACTION` is REJECTED, never padded.
  * A CROP WITH NO RE-FETCH RECORD IS A BUG. The record is validated before
    anything is written, and a missing field raises rather than degrading the
    crop.

Resumability is per crop and lock-free: each crop writes a `<crop_id>.json`
sidecar beside its PNG on success, or a `<crop_id>.reject.json` on rejection.
Either file's presence means "this crop is done", so a thread pool needs no
shared ledger and an interrupted run resumes exactly where it stopped.
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

from data.aerial.corpus.candidate import (
    CropCandidate, _validate_refetch_record,
)
from data.aerial.corpus.plan_pool import PoolEntry
from data.aerial.drivers.raster.footprint import FootprintBandError, split_footprint
from data.aerial.grid.resample import (
    MIN_VALID_FRACTION, ResampleError, grid_for_bbox, to_target_grid,
)
from data.aerial.identity import canonical_crop_hash, geo_identity
from data.aerial.types import NativeRead, NativeRequest, Provenance

TARGET_GSD_M = 1.0
CROP_PX = 1024
SUPPORTED_BIT_DEPTH = 8

FETCH_REJECT_REASONS = (
    "read_failed",                  # the driver raised; the crop is skipped, not lost
    "unsupported_bit_depth",        # rescaling would be §5 harmonisation
    "band_identity_unresolved",     # split_footprint refused to guess
    "coarser_than_target",          # would require upsampling (parent §4)
    "valid_fraction_below_minimum",  # design §5 invariant 3
    "missing_rgb_bands",
    "wrong_crop_size",
)


class MissingRgbBandsError(ValueError):
    pass


def crop_png_path(entry: PoolEntry) -> str:
    """Relative path of the crop's PNG. Sharded by block and 20 km split
    block so no directory holds more than a few thousand files."""
    return f"crops/{entry.block}/{entry.split_block_id}/{entry.crop_id}.png"


def valid_mask_path(record_or_entry) -> str:
    """Relative path of the crop's valid mask, if it has one.

    The mask is written ONLY when the crop is not fully valid, which is the
    minority case - but it must be written, because QC's missing-pixel and
    source-border checks need the mask and an RGB PNG cannot carry it. A
    reader that finds no mask file treats the crop as fully valid, which is
    exactly what its absence means.
    """
    base = (record_or_entry.png_path if hasattr(record_or_entry, "png_path")
            else crop_png_path(record_or_entry))
    return base[:-len(".png")] + ".valid.png"


def rgb_from(pixels: np.ndarray, band_order: Sequence[str]) -> np.ndarray:
    order = tuple(band_order)
    try:
        idx = [order.index(b) for b in ("R", "G", "B")]
    except ValueError as exc:
        raise MissingRgbBandsError(
            f"band order {order} does not contain R, G and B; the corpus ships "
            f"8-bit RGB (design D7)") from exc
    return np.ascontiguousarray(pixels[:, :, idx])


@dataclass(frozen=True)
class IngestRecord:
    """Everything fetch knows. QC and dedup fill the rest."""
    crop_id: str
    source_id: str
    product_id: str
    route_id: str
    tile_id: str
    block: str
    provider: str
    survey_id: str
    admin_region: str
    crs: str
    bbox: tuple[float, float, float, float]
    centroid_lonlat: tuple[float, float]
    spatial_cell_id: str
    split_block_id: str
    geo_identity: str
    canonical_crop_hash: str
    native_gsd_m: float
    delivered_gsd_m: float
    acquired_start: date | None
    acquired_end: date | None
    acquired_precision: str
    valid_fraction: float
    png_path: str
    provenance: Provenance
    licence_ref: str
    route_rendered: bool
    geometry: str

    def to_candidate(self, *, qc_status: str, qc_reasons: tuple[str, ...],
                     quality_score: float, dedup_group: str,
                     dedup_survivor: bool) -> CropCandidate:
        return CropCandidate(
            crop_id=self.crop_id, source_id=self.source_id, product_id=self.product_id,
            route_id=self.route_id, tile_id=self.tile_id, block=self.block,
            provider=self.provider, survey_id=self.survey_id,
            admin_region=self.admin_region, crs=self.crs, bbox=self.bbox,
            centroid_lonlat=self.centroid_lonlat,
            spatial_cell_id=self.spatial_cell_id, split_block_id=self.split_block_id,
            geo_identity=self.geo_identity,
            canonical_crop_hash=self.canonical_crop_hash,
            native_gsd_m=self.native_gsd_m, delivered_gsd_m=self.delivered_gsd_m,
            acquired_start=self.acquired_start, acquired_end=self.acquired_end,
            acquired_precision=self.acquired_precision,
            valid_fraction=self.valid_fraction, qc_status=qc_status,
            qc_reasons=qc_reasons, quality_score=quality_score,
            dedup_group=dedup_group, dedup_survivor=dedup_survivor,
            png_path=self.png_path, provenance=self.provenance,
            licence_ref=self.licence_ref, route_rendered=self.route_rendered)


@dataclass(frozen=True)
class FetchOutcome:
    crop_id: str
    status: str          # "written" | "skipped" | "rejected"
    reason: str = ""
    detail: str = ""
    record: IngestRecord | None = None


def _atomic_write(path: Path, write_fn) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.",
                                    suffix=".tmp")
    os.close(fd)
    try:
        write_fn(Path(tmp_name))
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def _record_to_json(rec: IngestRecord) -> dict:
    d = {f.name: getattr(rec, f.name) for f in dataclasses.fields(rec)}
    d["bbox"] = list(rec.bbox)
    d["centroid_lonlat"] = list(rec.centroid_lonlat)
    d["acquired_start"] = rec.acquired_start.isoformat() if rec.acquired_start else None
    d["acquired_end"] = rec.acquired_end.isoformat() if rec.acquired_end else None
    prov = dataclasses.asdict(rec.provenance)
    prov["native_window"] = list(rec.provenance.native_window)
    prov["transform"] = list(rec.provenance.transform)
    d["provenance"] = prov
    return d


def _record_from_json(d: dict) -> IngestRecord:
    prov = dict(d["provenance"])
    prov["native_window"] = tuple(prov["native_window"])
    prov["transform"] = tuple(prov["transform"])
    return IngestRecord(
        **{**d,
           "bbox": tuple(d["bbox"]),
           "centroid_lonlat": tuple(d["centroid_lonlat"]),
           "acquired_start": date.fromisoformat(d["acquired_start"])
           if d["acquired_start"] else None,
           "acquired_end": date.fromisoformat(d["acquired_end"])
           if d["acquired_end"] else None,
           "provenance": Provenance(**prov)})


def write_ingest_record(rec: IngestRecord, path: Path) -> Path:
    payload = json.dumps(_record_to_json(rec), indent=2, sort_keys=True) + "\n"
    _atomic_write(Path(path), lambda p: p.write_text(payload))
    return Path(path)


def read_ingest_record(path: Path) -> IngestRecord:
    return _record_from_json(json.loads(Path(path).read_text()))


def load_records(out_root: Path) -> tuple[IngestRecord, ...]:
    """Every successfully ingested crop under `out_root`, in sorted path order
    so a rebuild of the table is deterministic.

    Scoped to the `crops/` subtree on purpose: the run also writes
    `ingest_report.json` at the root, and a bare `rglob("*.json")` would try to
    parse it as a crop record.
    """
    root = Path(out_root) / "crops"
    if not root.exists():
        return ()
    paths = sorted(p for p in root.rglob("*.json") if not p.name.endswith(".reject.json"))
    return tuple(read_ingest_record(p) for p in paths)


def load_rgb(out_root: Path, record: IngestRecord) -> np.ndarray:
    with Image.open(Path(out_root) / record.png_path) as im:
        return np.asarray(im.convert("RGB"))


def load_valid_mask(out_root: Path, record: IngestRecord) -> np.ndarray:
    """The crop's valid mask. Absent file means fully valid - see
    `valid_mask_path`."""
    path = Path(out_root) / valid_mask_path(record)
    if not path.exists():
        return np.ones((CROP_PX, CROP_PX), bool)
    with Image.open(path) as im:
        return np.asarray(im.convert("L")) > 0


def _sidecar_paths(out_root: Path, entry: PoolEntry) -> tuple[Path, Path, Path]:
    png = Path(out_root) / crop_png_path(entry)
    return png, png.with_suffix(".json"), png.with_name(f"{entry.crop_id}.reject.json")


def _reject(entry: PoolEntry, reject_path: Path, reason: str,
            detail: str = "") -> FetchOutcome:
    """Design §5 invariant 5: every rejection is recorded WITH ITS REASON, on
    disk, so the QC report can be rebuilt without re-running the fetch."""
    payload = json.dumps({"crop_id": entry.crop_id, "reason": reason,
                          "detail": detail, "source_id": entry.source_id,
                          "product_id": entry.product_id, "tile_id": entry.tile_id,
                          "block": entry.block}, indent=2, sort_keys=True) + "\n"
    _atomic_write(reject_path, lambda p: p.write_text(payload))
    return FetchOutcome(entry.crop_id, "rejected", reason, detail)


def fetch_crop(entry: PoolEntry, *, raster, transport, out_root: Path) -> FetchOutcome:
    png_path, sidecar_path, reject_path = _sidecar_paths(out_root, entry)

    if sidecar_path.exists():
        return FetchOutcome(entry.crop_id, "skipped", "already_ingested",
                            record=read_ingest_record(sidecar_path))
    if reject_path.exists():
        prior = json.loads(reject_path.read_text())
        return FetchOutcome(entry.crop_id, "skipped", prior["reason"],
                            prior.get("detail", ""))

    req = NativeRequest(tile=entry.tile, bbox_native=entry.bbox,
                        delivered_gsd_m=entry.delivered_gsd_m, level=None)
    try:
        read = raster.read_native(req, transport=transport)
    except Exception as exc:            # noqa: BLE001 - one bad tile must not
        # abort a 85,000-crop run; the reason is persisted and the crop can be
        # retried by deleting its reject sidecar.
        return _reject(entry, reject_path, "read_failed", repr(exc))

    if read.radiometry.bit_depth != SUPPORTED_BIT_DEPTH:
        return _reject(entry, reject_path, "unsupported_bit_depth",
                       f"bit_depth={read.radiometry.bit_depth}; rescaling would be "
                       f"dataset-level radiometric harmonisation (parent §5)")

    try:
        pixels, footprint_valid = split_footprint(read.pixels, entry.declared_bands)
    except FootprintBandError as exc:
        return _reject(entry, reject_path, "band_identity_unresolved", str(exc))

    provenance = dataclasses.replace(
        read.provenance, source_id=entry.source_id, product_id=entry.product_id,
        route_id=entry.route_id, tile_id=entry.tile_id,
        licence_ref=entry.licence_ref, route_rendered=entry.route_rendered,
        delivered_gsd_m=entry.delivered_gsd_m)
    _validate_refetch_record(provenance)

    radiometry = dataclasses.replace(read.radiometry,
                                     band_order=tuple(entry.declared_bands))
    native = NativeRead(pixels=pixels, valid=read.valid & footprint_valid,
                        radiometry=radiometry, provenance=provenance)

    target = grid_for_bbox(entry.crs, entry.bbox, TARGET_GSD_M)
    if (target.width, target.height) != (CROP_PX, CROP_PX):
        return _reject(entry, reject_path, "wrong_crop_size",
                       f"grid is {target.width}x{target.height}, expected "
                       f"{CROP_PX}x{CROP_PX}")
    try:
        result = to_target_grid([native], target)
    except ResampleError as exc:
        return _reject(entry, reject_path, "coarser_than_target", str(exc))

    valid_fraction = float(result.valid.mean())
    if valid_fraction < MIN_VALID_FRACTION:
        return _reject(entry, reject_path, "valid_fraction_below_minimum",
                       f"valid_fraction={valid_fraction:.4f} < {MIN_VALID_FRACTION}; "
                       f"a crop below the minimum is rejected, never padded")

    try:
        rgb = rgb_from(result.pixels, radiometry.band_order)
    except MissingRgbBandsError as exc:
        return _reject(entry, reject_path, "missing_rgb_bands", str(exc))

    _atomic_write(png_path, lambda p: Image.fromarray(rgb, mode="RGB").save(
        p, format="PNG", compress_level=9))
    if not result.valid.all():
        mask_png = Path(out_root) / valid_mask_path(entry)
        mask_img = Image.fromarray((result.valid * 255).astype(np.uint8), mode="L")
        _atomic_write(mask_png,
                      lambda p: mask_img.save(p, format="PNG", compress_level=9))

    record = IngestRecord(
        crop_id=entry.crop_id, source_id=entry.source_id, product_id=entry.product_id,
        route_id=entry.route_id, tile_id=entry.tile_id, block=entry.block,
        provider=entry.provider, survey_id=entry.survey_id,
        admin_region=entry.admin_region, crs=entry.crs, bbox=entry.bbox,
        centroid_lonlat=entry.centroid_lonlat, spatial_cell_id=entry.spatial_cell_id,
        split_block_id=entry.split_block_id,
        geo_identity=geo_identity(entry.crs, entry.bbox, entry.acquired_start,
                                  entry.acquired_end),
        canonical_crop_hash=canonical_crop_hash(result),
        native_gsd_m=entry.native_gsd_m, delivered_gsd_m=entry.delivered_gsd_m,
        acquired_start=entry.acquired_start, acquired_end=entry.acquired_end,
        acquired_precision=entry.acquired_precision, valid_fraction=valid_fraction,
        png_path=crop_png_path(entry), provenance=provenance,
        licence_ref=entry.licence_ref, route_rendered=entry.route_rendered,
        geometry=entry.geometry)
    write_ingest_record(record, sidecar_path)
    return FetchOutcome(entry.crop_id, "written", record=record)
```

Note: `Image.fromarray(...).save(p, format="PNG")` is given an explicit `format` because the temp file has no `.png` extension.

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_fetch.py -q`
Expected: PASS, 18 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 18.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/fetch.py data/aerial/tests/test_corpus_fetch.py
git commit -m "corpus: single-crop ingest to 1 m PNG with the §6 re-fetch record (D1, D8)"
```

---

### Task 7: `fetch.py` — the resumable, parallel pool driver

**Files:**
- Modify: `data/aerial/corpus/fetch.py` (append)
- Test: `data/aerial/tests/test_corpus_fetch.py` (append)

**Interfaces:**
- Consumes: `fetch_crop`, `FetchOutcome`, `IngestRecord`; `drivers.registry.get_driver`; `sources.loader.iter_routes`.
- Produces: `DEFAULT_WORKERS = 8`, `FetchReport`, `fetch_pool(entries, *, driver_for, out_root, workers=DEFAULT_WORKERS) -> FetchReport`, `registry_driver_factory(registry, **driver_kwargs) -> Callable[[PoolEntry], tuple[object, object]]`.

- [ ] **Step 1: Write the failing test**

Append to `data/aerial/tests/test_corpus_fetch.py`:

```python
# ── the pool driver ───────────────────────────────────────────────────────────
from data.aerial.corpus.fetch import (  # noqa: E402
    DEFAULT_WORKERS, FetchReport, fetch_pool, registry_driver_factory,
)


def _entries_for(hrefs):
    """One entry per href, each on its own lattice cell so ids differ."""
    out = []
    for i, href in enumerate(hrefs):
        e = _entry(href, tile_id=f"t{i:03d}")
        out.append(dataclasses.replace(
            e, crop_id=f"dof050__epsg3794__{450 + i}_98",
            bbox=(BBOX[0] + i * 1024.0, BBOX[1], BBOX[2] + i * 1024.0, BBOX[3])))
    return out


def test_default_worker_count_is_the_measured_knee():
    assert DEFAULT_WORKERS == 8


def test_fetch_pool_writes_every_crop_and_reports_counts(tmp_path):
    hrefs = [_write_tif(tmp_path / f"s{i}.tif", _checkerboard(), ) for i in range(3)]
    entries = _entries_for(hrefs)
    # each source tif is georeferenced at BBOX, so point every entry back at
    # its own cell by rewriting the tile bbox too
    entries = [dataclasses.replace(
        e, tile=dataclasses.replace(e.tile, bbox=e.bbox), bbox=e.bbox)
        for e in entries]
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert isinstance(report, FetchReport)
    assert report.written == 3 and report.rejected == 0 and report.skipped == 0
    assert len(report.records) == 3


def test_fetch_pool_is_resumable(tmp_path):
    hrefs = [_write_tif(tmp_path / f"s{i}.tif", _checkerboard()) for i in range(2)]
    entries = [dataclasses.replace(
        e, tile=dataclasses.replace(e.tile, bbox=e.bbox))
        for e in _entries_for(hrefs)]
    root = tmp_path / "corpus"
    kw = dict(driver_for=lambda e: (CogRaster(), _LocalTransport()),
              out_root=root, workers=2)
    first = fetch_pool(entries, **kw)
    second = fetch_pool(entries, **kw)
    assert first.written == 2 and second.written == 0 and second.skipped == 2
    assert len(second.records) == 2


def test_fetch_pool_counts_every_rejection_by_reason(tmp_path):
    good = _write_tif(tmp_path / "good.tif", _checkerboard())
    holed = _checkerboard()
    holed[:1500, :, :] = 0
    bad = _write_tif(tmp_path / "bad.tif", holed, nodata=0)
    entries = [dataclasses.replace(e, tile=dataclasses.replace(e.tile, bbox=e.bbox))
               for e in _entries_for([good, bad])]
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.written == 1 and report.rejected == 1
    assert report.rejections["valid_fraction_below_minimum"] == 1


def test_fetch_pool_returns_outcomes_in_crop_id_order(tmp_path):
    hrefs = [_write_tif(tmp_path / f"s{i}.tif", _checkerboard()) for i in range(3)]
    entries = [dataclasses.replace(e, tile=dataclasses.replace(e.tile, bbox=e.bbox))
               for e in _entries_for(hrefs)]
    report = fetch_pool(entries,
                        driver_for=lambda e: (CogRaster(), _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    ids = [o.crop_id for o in report.outcomes]
    assert ids == sorted(ids)


def test_registry_driver_factory_builds_the_routes_declared_drivers():
    from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
    from data.aerial.drivers.transport.https import HttpsTransport

    reg = _wms_registry()
    factory = registry_driver_factory(reg)
    entry = dataclasses.replace(_entry("x"), route_id="gurs_wms")
    raster, transport = factory(entry)
    assert isinstance(raster, WmsGetMapRaster)
    assert isinstance(transport, HttpsTransport)


def test_registry_driver_factory_refuses_an_unknown_route():
    reg = _wms_registry()
    factory = registry_driver_factory(reg)
    entry = dataclasses.replace(_entry("x"), route_id="not_a_route")
    with pytest.raises(KeyError, match="not_a_route"):
        factory(entry)
```

Add these imports and the registry helper at the top of the test file:

```python
import dataclasses

from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)


def _wms_registry():
    rights = {n: {"decision": "allow", "evidence": ["ev"], "reviewed_on": "2026-07-29"}
              for n in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "(c) Test"}, rights=rights)
    route = AccessRoute(id="gurs_wms", rendered=True,
                        verification="verified_2026-07-29", delivered_gsd_m=0.5,
                        discovery={"driver": "ogc_wms_caps", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "wms_getmap"})
    prod = Product(id="dof050", geometry="ortho", native_gsd_m={"min": 0.5, "max": 0.5},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "jpeg", "quality": 90, "lossy": True},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "ttn5_formula"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=[route])
    return Registry(licences={"lic": lic},
                    sources=[Source(id="si_dof", name="GURS", block="si_neighbours",
                                    countries=["SI"], products=[prod])])
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_fetch.py -q`
Expected: FAIL — `ImportError: cannot import name 'DEFAULT_WORKERS' from 'data.aerial.corpus.fetch'`

- [ ] **Step 3: Write the implementation**

Append to `data/aerial/corpus/fetch.py`:

```python
# ── pool driver ───────────────────────────────────────────────────────────────
# 8 is the measured concurrency knee for OGC routes (Phase 0 throughput
# probes); more connections queue at the server rather than moving more bytes.
DEFAULT_WORKERS = 8


@dataclass(frozen=True)
class FetchReport:
    outcomes: tuple[FetchOutcome, ...]
    records: tuple[IngestRecord, ...]
    written: int
    skipped: int
    rejected: int
    rejections: dict          # reason -> count, for the QC report (§5 invariant 5)


def registry_driver_factory(registry, **driver_kwargs):
    """Build the raster and transport drivers a pool entry's route declares.

    Drivers are constructed PER ENTRY, inside the worker thread: a rasterio
    dataset handle and an HTTP session are not safe to share across threads,
    and a per-entry pair costs nothing next to the read itself.
    """
    from data.aerial.drivers.registry import get_driver
    from data.aerial.sources.loader import iter_routes

    routes = {(s.id, p.id, r.id): r for s, p, r in iter_routes(registry)}

    def factory(entry: PoolEntry):
        key = (entry.source_id, entry.product_id, entry.route_id)
        if key not in routes:
            raise KeyError(
                f"route {entry.route_id!r} is not declared for "
                f"{entry.source_id}/{entry.product_id}")
        route = routes[key]
        raster = get_driver("raster", route.raster.driver,
                            **driver_kwargs.get("raster", {}))
        transport = get_driver("transport", route.transport.driver,
                               **driver_kwargs.get("transport", {}))
        return raster, transport

    return factory


def fetch_pool(entries: Sequence[PoolEntry], *, driver_for, out_root: Path,
               workers: int = DEFAULT_WORKERS) -> FetchReport:
    """Ingest every entry, resumably and in parallel.

    Resumability is carried entirely by the per-crop sidecars, so this needs
    no shared mutable state and an interrupted run is restarted by calling it
    again with the same entries.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    def one(entry: PoolEntry) -> FetchOutcome:
        raster, transport = driver_for(entry)
        return fetch_crop(entry, raster=raster, transport=transport,
                          out_root=out_root)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        outcomes = list(pool.map(one, entries))

    outcomes.sort(key=lambda o: o.crop_id)
    rejections = Counter(o.reason for o in outcomes if o.status == "rejected")
    return FetchReport(
        outcomes=tuple(outcomes),
        records=tuple(o.record for o in outcomes if o.record is not None),
        written=sum(1 for o in outcomes if o.status == "written"),
        skipped=sum(1 for o in outcomes if o.status == "skipped"),
        rejected=sum(1 for o in outcomes if o.status == "rejected"),
        rejections=dict(rejections))
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_fetch.py -q`
Expected: PASS, 24 passed (18 from Task 6 plus 6).

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 6.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/fetch.py data/aerial/tests/test_corpus_fetch.py
git commit -m "corpus: resumable parallel fetch driver, 8 workers, per-reason rejection counts"
```

---

### Task 8: `qc.py` — coverage, colour and metadata rejections (parent §9, first half)

**Files:**
- Create: `data/aerial/corpus/qc.py`
- Test: `data/aerial/tests/test_corpus_qc.py`

**Interfaces:**
- Consumes: `probe.checks.CheckResult`; `grid.resample.MIN_VALID_FRACTION`; `types.Provenance`.
- Produces: `QC_REASONS`, `QC_GAPS`, `luma(rgb) -> np.ndarray`, `check_missing_pixels(valid)`, `check_source_border(rgb, valid)`, `check_false_colour(rgb, valid)`, `check_colour_failure(rgb, valid)`, `check_oblique(geometry)`, `check_orthorectification(provenance, bbox, *, tol_m=ORTHO_TOL_M)`, and the constants `MAX_INVALID_FRACTION`, `BORDER_RING_PX`, `MAX_BORDER_RING_INVALID_FRACTION`, `BORDER_FLAT_ROWS`, `BORDER_FLAT_STD`, `FALSE_COLOUR_RED_EXCESS_DN`, `FALSE_COLOUR_MAX_RG_CORR`, `MIN_BAND_STD`, `MAX_BAND_SATURATED_FRACTION`, `MAX_COLOUR_CAST`, `ORTHO_TOL_M`.

Every check is named **exactly** for the reason string it emits, so `reasons = tuple(c.name for c in checks if c.status == "fail")` is mechanical and no reason can be lost in translation.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_qc.py`:

```python
"""Parent §9 quality rejection checks.

Synthetic images only: every failure mode is constructed, so a threshold
change shows up as a test failure rather than as a silent corpus change.

    python -m pytest data/aerial/tests/test_corpus_qc.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.corpus.qc import (
    MAX_INVALID_FRACTION, QC_GAPS, QC_REASONS, check_colour_failure,
    check_false_colour, check_missing_pixels, check_oblique,
    check_orthorectification, check_source_border, luma,
)
from data.aerial.types import Provenance

N = 256


def _rng():
    return np.random.default_rng(0)


def _natural(n=N):
    """A plausible aerial frame: correlated channels, real texture."""
    rng = _rng()
    base = rng.integers(60, 190, size=(n, n), dtype=np.int32)
    out = np.stack([np.clip(base + 12, 0, 255), base, np.clip(base - 12, 0, 255)],
                   axis=2)
    return out.astype(np.uint8)


def _all_valid(n=N):
    return np.ones((n, n), bool)


def _prov(transform=(1.0, 0.0, 460_800.0, 0.0, -1.0, 101_376.0),
          window=(0, 0, 1024, 1024)):
    return Provenance(source_id="si_dof", product_id="dof050", route_id="r",
                      tile_id="t", native_window=window, level=None,
                      transform=transform, crs="EPSG:3794",
                      source_file_sha256=None, licence_ref="lic@2026-07-29",
                      route_rendered=False, delivered_gsd_m=1.0)


def test_every_reason_a_check_can_emit_is_declared():
    for name in ("missing_pixels", "source_border", "false_colour", "colour_failure",
                 "oblique_imagery", "orthorectification_error"):
        assert name in QC_REASONS


def test_the_watermark_gap_is_declared_not_silently_skipped():
    """Parent §9 lists watermarks; no detector exists (three failed attempts).
    Recording it as a gap is the honest alternative to a check that pretends."""
    joined = " ".join(QC_GAPS).lower()
    assert "watermark" in joined
    assert "orthorect" in joined


def test_luma_is_the_standard_weighting():
    px = np.zeros((1, 1, 3), np.uint8)
    px[0, 0] = (255, 0, 0)
    assert abs(float(luma(px)[0, 0]) - 76.245) < 0.01


# ── missing pixels ────────────────────────────────────────────────────────────
def test_a_fully_valid_crop_passes_the_missing_pixel_check():
    assert check_missing_pixels(_all_valid()).status == "pass"


def test_any_meaningful_invalid_area_is_rejected():
    valid = _all_valid()
    valid[:20, :] = False        # ~7.8% invalid, above the 2% tolerance
    r = check_missing_pixels(valid)
    assert r.status == "fail" and r.name == "missing_pixels"
    assert r.metrics["invalid_fraction"] > MAX_INVALID_FRACTION


def test_a_negligible_speckle_of_invalid_pixels_is_tolerated():
    valid = _all_valid()
    valid[0, :10] = False
    assert check_missing_pixels(valid).status == "pass"


# ── source borders ────────────────────────────────────────────────────────────
def test_a_clean_frame_has_no_source_border():
    assert check_source_border(_natural(), _all_valid()).status == "pass"


def test_an_invalid_ring_at_the_frame_edge_is_a_source_border():
    valid = _all_valid()
    valid[:3, :] = False
    valid[:, :3] = False
    r = check_source_border(_natural(), valid)
    assert r.status == "fail" and r.name == "source_border"


def test_a_flat_burned_in_edge_band_is_a_source_border():
    """Fully 'valid' pixels that are a constant strip along the frame edge are
    a burned-in border, which the valid mask cannot see."""
    img = _natural()
    img[:6, :, :] = 0
    r = check_source_border(img, _all_valid())
    assert r.status == "fail"
    assert r.metrics["flat_edge_rows"] >= 6


# ── false colour ──────────────────────────────────────────────────────────────
def test_natural_rgb_is_not_false_colour():
    assert check_false_colour(_natural(), _all_valid()).status == "pass"


def test_colour_infrared_is_rejected_as_false_colour():
    """NIR in the red channel: red dominates and decorrelates from green."""
    rng = _rng()
    img = np.stack([rng.integers(150, 255, (N, N)),
                    rng.integers(60, 110, (N, N)),
                    rng.integers(50, 100, (N, N))], axis=2).astype(np.uint8)
    r = check_false_colour(img, _all_valid())
    assert r.status == "fail" and r.name == "false_colour"


# ── colour failures ───────────────────────────────────────────────────────────
def test_a_normal_frame_has_no_colour_failure():
    assert check_colour_failure(_natural(), _all_valid()).status == "pass"


def test_a_dead_channel_is_a_colour_failure():
    img = _natural()
    img[..., 2] = 128
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and r.name == "colour_failure"
    assert "constant" in r.detail


def test_a_clipped_channel_is_a_colour_failure():
    rng = _rng()
    img = _natural()
    mask = rng.random((N, N)) < 0.4
    img[..., 0][mask] = 255
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and "saturat" in r.detail


def test_a_strong_global_cast_is_a_colour_failure():
    rng = _rng()
    img = np.stack([rng.integers(190, 230, (N, N)),
                    rng.integers(80, 120, (N, N)),
                    rng.integers(80, 120, (N, N))], axis=2).astype(np.uint8)
    r = check_colour_failure(img, _all_valid())
    assert r.status == "fail" and "cast" in r.detail


# ── metadata-driven checks ────────────────────────────────────────────────────
def test_ortho_geometry_passes_the_oblique_check():
    assert check_oblique("ortho").status == "pass"
    assert check_oblique("true_ortho").status == "pass"


def test_frame_geometry_is_rejected_as_oblique():
    r = check_oblique("frame")
    assert r.status == "fail" and r.name == "oblique_imagery"


def test_a_correctly_placed_read_passes_the_orthorectification_check():
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    assert check_orthorectification(_prov(), bbox).status == "pass"


def test_a_displaced_read_is_an_orthorectification_error():
    bbox = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
    shifted = _prov(transform=(1.0, 0.0, 460_812.0, 0.0, -1.0, 101_376.0))
    r = check_orthorectification(shifted, bbox)
    assert r.status == "fail" and r.name == "orthorectification_error"
    assert r.metrics["max_corner_delta_m"] >= 12.0
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_qc.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.qc'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/qc.py`:

```python
"""Per-crop quality rejection (parent §9), one named check per reason.

Each check returns a `probe.checks.CheckResult` whose NAME IS THE REASON
STRING, so the reason list is `tuple(c.name for c in checks if c.status ==
"fail")` and a rejection can never be counted without being explained (design
§5 invariant 5).

Thresholds are deliberately conservative, in the same spirit as
`probe.checks.MAX_SATURATED_FRACTION`: legitimate high-contrast aerial imagery
- snow, deep alpine shadow, a bright quarry - must not be thrown away, so a
check fires only on the signature of a genuine defect.

WHAT THESE CHECKS DO NOT COVER (declared, not hidden - see `QC_GAPS`):

  * WATERMARKS / LABELS / OVERLAYS. Parent §9 lists them; no reliable detector
    exists after three failed attempts, and the failure is unresolved. Wave A
    admits only unrendered native routes, where the failure mode does not
    arise, so this does not block the pilot - but it does block ever admitting
    a rendered route on QC evidence alone. There is deliberately no check
    here that pretends otherwise.
  * ORTHORECTIFICATION, fully. `check_orthorectification` measures
    georeferencing displacement, which is the auditable part. Building lean
    and seam smear need a reference image and are not detected.
"""
from __future__ import annotations

import numpy as np

from data.aerial.probe.checks import CheckResult
from data.aerial.types import Provenance

QC_REASONS = (
    "missing_pixels", "source_border", "cloud", "shadow", "haze", "mosaic_seam",
    "severe_compression", "sharpening_halo", "false_colour", "colour_failure",
    "oblique_imagery", "orthorectification_error",
)

QC_GAPS = (
    "watermarks / labels / overlays (parent §9): no reliable detector after three "
    "failed attempts; unresolved. Wave A uses only unrendered native routes, where "
    "the failure mode does not arise. No QC check depends on it.",
    "orthorectification errors (parent §9): only georeferencing displacement is "
    "measured. Building lean and mosaic smear require a reference image and are "
    "not detected.",
)

# Parent §9 rejects missing pixels outright; 2% absorbs mask speckle at a
# resample boundary without admitting a real hole.
MAX_INVALID_FRACTION = 0.02
BORDER_RING_PX = 8
MAX_BORDER_RING_INVALID_FRACTION = 0.25
BORDER_FLAT_ROWS = 4
BORDER_FLAT_STD = 1.0
FALSE_COLOUR_RED_EXCESS_DN = 40.0
FALSE_COLOUR_MAX_RG_CORR = 0.30
MIN_BAND_STD = 1.0
MAX_BAND_SATURATED_FRACTION = 0.35
MAX_COLOUR_CAST = 0.35
ORTHO_TOL_M = 1.0


def luma(rgb: np.ndarray) -> np.ndarray:
    a = rgb.astype(np.float64)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


def check_missing_pixels(valid: np.ndarray) -> CheckResult:
    frac = float(1.0 - valid.mean())
    metrics = {"invalid_fraction": frac}
    if frac > MAX_INVALID_FRACTION:
        return CheckResult("missing_pixels", "fail",
                           f"invalid fraction {frac:.4f} exceeds "
                           f"{MAX_INVALID_FRACTION}", metrics)
    return CheckResult("missing_pixels", "pass", metrics=metrics)


def _flat_edge_rows(l: np.ndarray) -> int:
    """Longest run of constant lines starting at any frame edge. A burned-in
    border is fully 'valid' and therefore invisible to the mask."""
    best = 0
    for arr in (l, l[::-1], l.T, l.T[::-1]):
        run = 0
        for i in range(min(BORDER_RING_PX * 4, arr.shape[0])):
            if float(arr[i].std()) < BORDER_FLAT_STD:
                run += 1
            else:
                break
        best = max(best, run)
    return best


def check_source_border(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    ring = np.zeros(valid.shape, bool)
    ring[:BORDER_RING_PX, :] = True
    ring[-BORDER_RING_PX:, :] = True
    ring[:, :BORDER_RING_PX] = True
    ring[:, -BORDER_RING_PX:] = True
    ring_invalid = float(1.0 - valid[ring].mean())
    flat_rows = _flat_edge_rows(luma(rgb))
    metrics = {"ring_invalid_fraction": ring_invalid, "flat_edge_rows": flat_rows}
    if ring_invalid > MAX_BORDER_RING_INVALID_FRACTION:
        return CheckResult("source_border", "fail",
                           f"{ring_invalid:.3f} of the frame edge is invalid", metrics)
    if flat_rows >= BORDER_FLAT_ROWS:
        return CheckResult("source_border", "fail",
                           f"{flat_rows} constant lines at the frame edge look like a "
                           f"burned-in border", metrics)
    return CheckResult("source_border", "pass", metrics=metrics)


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a = a.astype(np.float64).ravel()
    b = b.astype(np.float64).ravel()
    if a.std() < 1e-9 or b.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def check_false_colour(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    """Colour-infrared delivered as if it were RGB: near-infrared lands in the
    red channel, so red dominates AND decorrelates from green (in natural
    colour the two track each other closely)."""
    px = rgb[valid]
    means = [float(px[:, i].mean()) for i in range(3)]
    excess = means[0] - max(means[1], means[2])
    corr_rg = _corr(rgb[..., 0][valid], rgb[..., 1][valid])
    metrics = {"band_means": means, "red_excess_dn": excess, "corr_rg": corr_rg}
    if excess > FALSE_COLOUR_RED_EXCESS_DN and corr_rg < FALSE_COLOUR_MAX_RG_CORR:
        return CheckResult("false_colour", "fail",
                           f"red exceeds green/blue by {excess:.1f} DN with "
                           f"red-green correlation {corr_rg:.3f}", metrics)
    return CheckResult("false_colour", "pass", metrics=metrics)


def check_colour_failure(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    px = rgb[valid].astype(np.float64)
    stds = [float(px[:, i].std()) for i in range(3)]
    sats = [float(np.mean(px[:, i] >= 254)) for i in range(3)]
    means = [float(px[:, i].mean()) for i in range(3)]
    grand = float(np.mean(means))
    cast = max(abs(m - grand) for m in means) / grand if grand > 0 else 0.0
    metrics = {"band_std": stds, "band_saturated_fraction": sats,
               "band_means": means, "colour_cast": cast}
    flat = [i for i, s in enumerate(stds) if s < MIN_BAND_STD]
    if flat:
        return CheckResult("colour_failure", "fail",
                           f"constant band(s) at index {flat}", metrics)
    clipped = [i for i, s in enumerate(sats) if s > MAX_BAND_SATURATED_FRACTION]
    if clipped:
        return CheckResult("colour_failure", "fail",
                           f"saturated band(s) at index {clipped}", metrics)
    if cast > MAX_COLOUR_CAST:
        return CheckResult("colour_failure", "fail",
                           f"global colour cast {cast:.3f} exceeds {MAX_COLOUR_CAST}",
                           metrics)
    return CheckResult("colour_failure", "pass", metrics=metrics)


def check_oblique(geometry: str) -> CheckResult:
    """Parent §9 rejects oblique imagery. Obliqueness is a product property
    the registry already states (`geometry`), and it is not recoverable from a
    single crop's pixels - so it is checked where it is actually known."""
    if geometry in ("ortho", "true_ortho", "rendered_mosaic"):
        return CheckResult("oblique_imagery", "pass", metrics={"geometry": geometry})
    return CheckResult("oblique_imagery", "fail",
                       f"product geometry {geometry!r} is not orthorectified",
                       {"geometry": geometry})


def check_orthorectification(provenance: Provenance,
                             bbox: tuple[float, float, float, float], *,
                             tol_m: float = ORTHO_TOL_M) -> CheckResult:
    """Displacement between the ground the crop asked for and the ground the
    source actually delivered. Same arithmetic as
    `probe.checks.check_georeferencing`, applied per crop."""
    a, _, c, _, e, f = provenance.transform
    _, _, w, h = provenance.native_window
    got = (c, f + e * h, c + a * w, f)
    delta = max(abs(g - r) for g, r in zip(got, bbox))
    metrics = {"max_corner_delta_m": delta, "got_bbox": list(got),
               "expected_bbox": list(bbox)}
    if delta > tol_m:
        return CheckResult("orthorectification_error", "fail",
                           f"corner displacement {delta:.3f} m exceeds {tol_m} m",
                           metrics)
    return CheckResult("orthorectification_error", "pass", metrics=metrics)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_qc.py -q`
Expected: PASS, 20 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 20.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/qc.py data/aerial/tests/test_corpus_qc.py
git commit -m "corpus: QC coverage, border, colour and geometry rejections (parent §9)"
```

---

### Task 9: `qc.py` — cloud/shadow/haze, seams, compression, halos, and `quality_score`

**Files:**
- Modify: `data/aerial/corpus/qc.py` (append)
- Test: `data/aerial/tests/test_corpus_qc.py` (append)

**Interfaces:**
- Consumes: everything from Task 8; `scipy.ndimage`.
- Produces: `check_cloud(rgb, valid)`, `check_shadow(rgb, valid)`, `check_haze(rgb, valid)`, `check_mosaic_seam(rgb, valid)`, `check_severe_compression(rgb, valid)`, `check_sharpening_halo(rgb, valid)`, `QcResult`, `run_qc(rgb, valid, *, geometry, provenance, bbox) -> QcResult`, `quality_score(metrics, valid_fraction) -> float`, and the constants `MAX_CLOUD_FRACTION`, `CLOUD_MIN_CHANNEL_DN`, `CLOUD_MAX_SATURATION`, `MAX_CLOUD_LOCAL_STD`, `MAX_SHADOW_FRACTION`, `SHADOW_LUMA_DN`, `MAX_BLACK_POINT_DN`, `MIN_CONTRAST_DN`, `SNOW_MEDIAN_LUMA_DN`, `SEAM_MEDIAN_STEP_DN`, `SEAM_CONSISTENCY`, `MAX_BLOCKINESS`, `HALO_OVERSHOOT_DN`, `MAX_HALO_RATIO`, `DETAIL_REFERENCE_GRADIENT`, `BLACK_POINT_REFERENCE_DN`.

- [ ] **Step 1: Write the failing test**

Append to `data/aerial/tests/test_corpus_qc.py`:

```python
# ── pixel-artefact checks ─────────────────────────────────────────────────────
import io  # noqa: E402

from PIL import Image  # noqa: E402

from data.aerial.corpus.qc import (  # noqa: E402
    MAX_BLOCKINESS, MAX_CLOUD_FRACTION, QcResult, check_cloud, check_haze,
    check_mosaic_seam, check_severe_compression, check_shadow,
    check_sharpening_halo, quality_score, run_qc,
)


def _photo(n=N):
    """Smooth, textured, plausible aerial content: low-frequency structure
    plus mild sensor noise, unlike the uniform noise of `_natural`."""
    y, x = np.mgrid[0:n, 0:n].astype(np.float64)
    base = (100.0 + 30.0 * np.sin(x / 23.0) + 25.0 * np.cos(y / 17.0)
            + 8.0 * np.sin((x + y) / 7.0))
    base = base + np.random.default_rng(1).normal(0.0, 2.0, size=(n, n))
    img = np.stack([base + 8.0, base, base - 8.0], axis=2)
    return np.clip(img, 0, 255).astype(np.uint8)


def test_a_clear_frame_passes_cloud_shadow_and_haze():
    img, valid = _photo(), _all_valid()
    assert check_cloud(img, valid).status == "pass"
    assert check_shadow(img, valid).status == "pass"
    assert check_haze(img, valid).status == "pass"


def test_a_flat_white_patch_is_a_cloud():
    img = _photo()
    img[:100, :, :] = (240, 242, 238)      # ~39% of the frame, textureless
    r = check_cloud(img, _all_valid())
    assert r.status == "fail" and r.name == "cloud"
    assert r.metrics["cloud_fraction"] > MAX_CLOUD_FRACTION


def test_textured_snow_is_not_counted_as_cloud():
    """Parent §8 permits limited snow imagery, labelled. Snow keeps terrain
    texture; cloud does not."""
    rng = np.random.default_rng(3)
    img = np.clip(np.stack([rng.normal(215, 10, (N, N))] * 3, axis=2), 0, 255
                  ).astype(np.uint8)
    assert check_cloud(img, _all_valid()).status == "pass"


def test_a_deeply_shadowed_frame_is_rejected():
    img = _photo()
    img[:120, :, :] = 15
    r = check_shadow(img, _all_valid())
    assert r.status == "fail" and r.name == "shadow"


def test_a_hazy_frame_is_rejected():
    """Haze lifts the black point and crushes contrast at medium luma."""
    img = np.clip(_photo().astype(np.float64) * 0.4 + 130.0, 0, 255).astype(np.uint8)
    r = check_haze(img, _all_valid())
    assert r.status == "fail" and r.name == "haze"


def test_a_bright_snowfield_is_not_rejected_as_haze():
    rng = np.random.default_rng(4)
    img = np.clip(np.stack([rng.normal(215, 8, (N, N))] * 3, axis=2), 0, 255
                  ).astype(np.uint8)
    assert check_haze(img, _all_valid()).status == "pass"


def test_a_clean_frame_has_no_mosaic_seam():
    assert check_mosaic_seam(_photo(), _all_valid()).status == "pass"


def test_a_tonal_step_across_the_whole_frame_is_a_mosaic_seam():
    img = _photo().astype(np.int32)
    img[:, N // 2:, :] += 25
    r = check_mosaic_seam(np.clip(img, 0, 255).astype(np.uint8), _all_valid())
    assert r.status == "fail" and r.name == "mosaic_seam"
    assert r.metrics["seam_count"] >= 1


def test_a_clean_frame_is_not_flagged_as_severely_compressed():
    r = check_severe_compression(_photo(), _all_valid())
    assert r.status == "pass"
    assert r.metrics["blockiness"] < MAX_BLOCKINESS


def test_heavy_jpeg_blocking_is_rejected():
    buf = io.BytesIO()
    Image.fromarray(_photo(), mode="RGB").save(buf, format="JPEG", quality=8)
    buf.seek(0)
    img = np.asarray(Image.open(buf).convert("RGB"))
    r = check_severe_compression(img, _all_valid())
    assert r.status == "fail" and r.name == "severe_compression"


def test_a_clean_step_edge_is_not_a_sharpening_halo():
    img = _photo()
    img[:, N // 2:, :] = np.clip(img[:, N // 2:, :].astype(np.int32) + 90,
                                 0, 255).astype(np.uint8)
    assert check_sharpening_halo(img, _all_valid()).status == "pass"


def test_unsharp_ringing_is_a_sharpening_halo():
    from scipy.ndimage import gaussian_filter
    base = _photo().astype(np.float64)
    base[:, N // 2:, :] += 90.0
    sharp = base + 2.5 * (base - gaussian_filter(base, sigma=(2.0, 2.0, 0.0)))
    img = np.clip(sharp, 0, 255).astype(np.uint8)
    r = check_sharpening_halo(img, _all_valid())
    assert r.status == "fail" and r.name == "sharpening_halo"


# ── the whole suite ───────────────────────────────────────────────────────────
def _bbox():
    return (460_800.0, 100_352.0, 461_824.0, 101_376.0)


def test_run_qc_passes_a_clean_crop():
    res = run_qc(_photo(), _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert isinstance(res, QcResult)
    assert res.status == "pass" and res.reasons == ()
    assert 0.0 < res.score <= 1.0


def test_run_qc_runs_every_check_even_after_one_fails():
    """A rejection report that stops at the first failure cannot say WHY a
    crop was bad, only that it was."""
    img = _photo()
    img[:100, :, :] = (240, 242, 238)
    res = run_qc(img, _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert len(res.checks) == len(QC_REASONS)
    assert {c.name for c in res.checks} == set(QC_REASONS)


def test_run_qc_records_every_reason_and_scores_a_rejection_zero():
    img = _photo()
    img[:100, :, :] = (240, 242, 238)
    res = run_qc(img, _all_valid(), geometry="frame", provenance=_prov(),
                 bbox=_bbox())
    assert res.status == "reject"
    assert "cloud" in res.reasons and "oblique_imagery" in res.reasons
    assert set(res.reasons) <= set(QC_REASONS)
    assert res.score == 0.0


def test_run_qc_reasons_are_exactly_the_failing_check_names():
    img = _photo()
    img[:120, :, :] = 15
    res = run_qc(img, _all_valid(), geometry="ortho", provenance=_prov(),
                 bbox=_bbox())
    assert set(res.reasons) == {c.name for c in res.checks if c.status == "fail"}


def test_quality_score_rewards_valid_coverage_and_detail():
    low = quality_score({"cloud_fraction": 0.0, "black_point_dn": 20.0,
                         "blockiness": 1.0, "halo_ratio": 0.0,
                         "mean_gradient": 2.0}, valid_fraction=0.6)
    high = quality_score({"cloud_fraction": 0.0, "black_point_dn": 20.0,
                          "blockiness": 1.0, "halo_ratio": 0.0,
                          "mean_gradient": 24.0}, valid_fraction=1.0)
    assert 0.0 <= low < high <= 1.0


def test_quality_score_is_penalised_by_every_artefact_metric():
    clean = {"cloud_fraction": 0.0, "black_point_dn": 20.0, "blockiness": 1.0,
             "halo_ratio": 0.0, "mean_gradient": 24.0}
    for key, worse in (("cloud_fraction", 0.05), ("black_point_dn", 140.0),
                       ("blockiness", MAX_BLOCKINESS), ("halo_ratio", 1.0)):
        assert quality_score({**clean, key: worse}, valid_fraction=1.0) < \
            quality_score(clean, valid_fraction=1.0)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_qc.py -q`
Expected: FAIL — `ImportError: cannot import name 'check_cloud' from 'data.aerial.corpus.qc'`

- [ ] **Step 3: Write the implementation**

Append to `data/aerial/corpus/qc.py`:

```python
# ── pixel-artefact checks ─────────────────────────────────────────────────────
from dataclasses import dataclass  # noqa: E402

from scipy.ndimage import median_filter, minimum_filter, sobel, uniform_filter  # noqa: E402

MAX_CLOUD_FRACTION = 0.05
CLOUD_MIN_CHANNEL_DN = 200.0
CLOUD_MAX_SATURATION = 0.15
# Cloud is bright, neutral AND textureless. The texture term is what keeps
# snow - which parent §8 permits, labelled - out of the cloud count. A
# genuinely featureless snowfield is indistinguishable from cloud in one crop
# and is rejected; that conservative bias is declared in QC_GAPS.
MAX_CLOUD_LOCAL_STD = 6.0

SHADOW_LUMA_DN = 35.0
MAX_SHADOW_FRACTION = 0.35

# Haze lifts the black point and crushes contrast while leaving luma in the
# mid range. All three must hold, so a bright snowfield (high black point,
# low contrast, but very high median luma) is not mislabelled.
MAX_BLACK_POINT_DN = 70.0
MIN_CONTRAST_DN = 60.0
SNOW_MEDIAN_LUMA_DN = 190.0

SEAM_MEDIAN_STEP_DN = 8.0
SEAM_CONSISTENCY = 0.90
SEAM_EDGE_MARGIN_PX = 2

MAX_BLOCKINESS = 1.6
JPEG_BLOCK_PX = 8

HALO_OVERSHOOT_DN = 20.0
MAX_HALO_RATIO = 0.25
HALO_EDGE_QUANTILE = 0.99
HALO_MEDIAN_SIZE = 9

DETAIL_REFERENCE_GRADIENT = 24.0
BLACK_POINT_REFERENCE_DN = 140.0


def _local_std(l: np.ndarray, size: int = 9) -> np.ndarray:
    mean = uniform_filter(l, size=size)
    mean_sq = uniform_filter(l * l, size=size)
    return np.sqrt(np.clip(mean_sq - mean * mean, 0.0, None))


def check_cloud(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    a = rgb.astype(np.float64)
    mx, mn = a.max(axis=2), a.min(axis=2)
    saturation = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1.0), 0.0)
    texture = _local_std(luma(rgb))
    cloudy = ((mn > CLOUD_MIN_CHANNEL_DN) & (saturation < CLOUD_MAX_SATURATION)
              & (texture < MAX_CLOUD_LOCAL_STD))
    frac = float(cloudy[valid].mean()) if valid.any() else 0.0
    metrics = {"cloud_fraction": frac}
    if frac > MAX_CLOUD_FRACTION:
        return CheckResult("cloud", "fail",
                           f"cloud fraction {frac:.4f} exceeds {MAX_CLOUD_FRACTION}",
                           metrics)
    return CheckResult("cloud", "pass", metrics=metrics)


def check_shadow(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    l = luma(rgb)
    frac = float((l[valid] < SHADOW_LUMA_DN).mean()) if valid.any() else 0.0
    metrics = {"shadow_fraction": frac}
    if frac > MAX_SHADOW_FRACTION:
        return CheckResult("shadow", "fail",
                           f"deep-shadow fraction {frac:.4f} exceeds "
                           f"{MAX_SHADOW_FRACTION}", metrics)
    return CheckResult("shadow", "pass", metrics=metrics)


def check_haze(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    l = luma(rgb)
    mn = rgb.astype(np.float64).min(axis=2)
    black_point = float(np.percentile(mn[valid], 2.0))
    contrast = float(np.percentile(l[valid], 98.0) - np.percentile(l[valid], 2.0))
    median_luma = float(np.median(l[valid]))
    metrics = {"black_point_dn": black_point, "contrast_dn": contrast,
               "median_luma_dn": median_luma}
    if (black_point > MAX_BLACK_POINT_DN and contrast < MIN_CONTRAST_DN
            and median_luma < SNOW_MEDIAN_LUMA_DN):
        return CheckResult("haze", "fail",
                           f"black point {black_point:.1f} DN with contrast "
                           f"{contrast:.1f} DN at median luma {median_luma:.1f} DN",
                           metrics)
    return CheckResult("haze", "pass", metrics=metrics)


def _seam_count(l: np.ndarray, axis: int) -> int:
    """Boundaries where the tonal step is large AND consistent along the whole
    frame. A natural feature rarely runs the full 1024 px with one sign."""
    d = np.diff(l, axis=axis)
    other = 1 - axis
    med = np.median(d, axis=other)
    consistency = np.mean(np.sign(d) == np.expand_dims(np.sign(med), axis=other),
                          axis=other)
    hit = (np.abs(med) >= SEAM_MEDIAN_STEP_DN) & (consistency >= SEAM_CONSISTENCY)
    hit[:SEAM_EDGE_MARGIN_PX] = False
    hit[-SEAM_EDGE_MARGIN_PX:] = False
    return int(hit.sum())


def check_mosaic_seam(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    l = luma(rgb)
    count = _seam_count(l, axis=1) + _seam_count(l, axis=0)
    metrics = {"seam_count": count}
    if count > 0:
        return CheckResult("mosaic_seam", "fail",
                           f"{count} full-frame tonal discontinuit(ies)", metrics)
    return CheckResult("mosaic_seam", "pass", metrics=metrics)


def check_severe_compression(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    """JPEG blocking: absolute differences concentrated on the 8-pixel grid."""
    l = luma(rgb)
    ratios = []
    for axis in (0, 1):
        d = np.abs(np.diff(l, axis=axis))
        idx = np.arange(1, l.shape[axis])
        on_grid = (idx % JPEG_BLOCK_PX) == 0
        if not on_grid.any() or on_grid.all():
            continue
        take = (lambda m: d[m, :]) if axis == 0 else (lambda m: d[:, m])
        grid_mean = float(take(on_grid).mean())
        other_mean = float(take(~on_grid).mean())
        ratios.append(grid_mean / max(other_mean, 1e-6))
    blockiness = max(ratios) if ratios else 1.0
    metrics = {"blockiness": blockiness}
    if blockiness > MAX_BLOCKINESS:
        return CheckResult("severe_compression", "fail",
                           f"8-pixel-grid blockiness {blockiness:.3f} exceeds "
                           f"{MAX_BLOCKINESS}", metrics)
    return CheckResult("severe_compression", "pass", metrics=metrics)


def check_sharpening_halo(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    """Unsharp ringing: values that a median filter removes because they lie
    outside the local structure. A clean step edge survives a median filter
    unchanged; an overshoot ring does not."""
    l = luma(rgb)
    gx, gy = sobel(l, axis=1), sobel(l, axis=0)
    magnitude = np.hypot(gx, gy)
    threshold = float(np.quantile(magnitude, HALO_EDGE_QUANTILE))
    edge = magnitude >= threshold
    base = median_filter(l, size=HALO_MEDIAN_SIZE)
    excess = np.abs(l - base)
    ratio = float((excess[edge] > HALO_OVERSHOOT_DN).mean()) if edge.any() else 0.0
    metrics = {"halo_ratio": ratio, "mean_gradient": float(magnitude.mean())}
    if ratio > MAX_HALO_RATIO:
        return CheckResult("sharpening_halo", "fail",
                           f"{ratio:.3f} of edge pixels overshoot the local "
                           f"structure by more than {HALO_OVERSHOOT_DN} DN", metrics)
    return CheckResult("sharpening_halo", "pass", metrics=metrics)


# ── the suite ─────────────────────────────────────────────────────────────────
def _clamp01(v: float) -> float:
    return float(min(1.0, max(0.0, v)))


def quality_score(metrics: dict, valid_fraction: float) -> float:
    """Higher is better; the allocator orders candidates by this.

    Weights sum to 1.0 and every term is a bounded, measured quantity, so a
    score is reproducible from the stored metrics without re-reading pixels.
    """
    detail = _clamp01(metrics.get("mean_gradient", 0.0) / DETAIL_REFERENCE_GRADIENT)
    cloud = _clamp01(metrics.get("cloud_fraction", 0.0) / MAX_CLOUD_FRACTION)
    haze = _clamp01(metrics.get("black_point_dn", 0.0) / BLACK_POINT_REFERENCE_DN)
    block = _clamp01((metrics.get("blockiness", 1.0) - 1.0) / (MAX_BLOCKINESS - 1.0))
    halo = _clamp01(metrics.get("halo_ratio", 0.0) / MAX_HALO_RATIO)
    return _clamp01(0.30 * _clamp01(valid_fraction)
                    + 0.25 * detail
                    + 0.15 * (1.0 - cloud)
                    + 0.10 * (1.0 - haze)
                    + 0.10 * (1.0 - block)
                    + 0.10 * (1.0 - halo))


@dataclass(frozen=True)
class QcResult:
    status: str                       # "pass" | "reject"
    reasons: tuple[str, ...]
    score: float
    checks: tuple[CheckResult, ...]
    metrics: dict


def run_qc(rgb: np.ndarray, valid: np.ndarray, *, geometry: str,
           provenance: Provenance, bbox: tuple[float, float, float, float]
           ) -> QcResult:
    """Every parent §9 check, every time. No short-circuit: a report that
    stops at the first failure cannot say why a crop was bad."""
    checks = (
        check_missing_pixels(valid),
        check_source_border(rgb, valid),
        check_cloud(rgb, valid),
        check_shadow(rgb, valid),
        check_haze(rgb, valid),
        check_mosaic_seam(rgb, valid),
        check_severe_compression(rgb, valid),
        check_sharpening_halo(rgb, valid),
        check_false_colour(rgb, valid),
        check_colour_failure(rgb, valid),
        check_oblique(geometry),
        check_orthorectification(provenance, bbox),
    )
    metrics: dict = {}
    for c in checks:
        metrics.update(c.metrics)
    reasons = tuple(c.name for c in checks if c.status == "fail")
    status = "reject" if reasons else "pass"
    score = 0.0 if reasons else quality_score(metrics, float(valid.mean()))
    return QcResult(status=status, reasons=reasons, score=score,
                    checks=checks, metrics=metrics)
```

Note on `_seam_count`'s `axis` convention: `axis=1` differences neighbouring
columns and produces one value per vertical boundary (a vertical seam);
`axis=0` does the same for horizontal boundaries. `np.expand_dims(...,
axis=other)` broadcasts the per-boundary median back over the perpendicular
direction, which is what makes `consistency` a per-boundary fraction.

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_qc.py -q`
Expected: PASS, 39 passed (20 from Task 8 plus 19).

If `test_a_clean_frame_is_not_flagged_as_severely_compressed` or
`test_a_clean_step_edge_is_not_a_sharpening_halo` fails, the fixture is the
thing to inspect, not the threshold: both metrics are ratios calibrated so a
smooth, mildly noisy frame sits near 1.0 and 0.0 respectively. Print
`r.metrics` before touching a constant, and if a constant genuinely must move,
say so in the commit message with the measured value.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 19.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/qc.py data/aerial/tests/test_corpus_qc.py
git commit -m "corpus: cloud/shadow/haze, seam, compression and halo QC plus quality_score"
```

---

### Task 10: `dedup.py` — geographic dedup (D4, stage 1)

**Files:**
- Create: `data/aerial/corpus/dedup.py`
- Test: `data/aerial/tests/test_corpus_dedup.py`

**Interfaces:**
- Consumes: `candidate.CropCandidate`; `sources.schema.Registry`, `SUITABILITY_RATINGS`.
- Produces: `RATING_ORDER`, `GROUND_KEY_CRS = "EPSG:6933"`, `GROUND_SNAP_M = 64.0`, `UnionFind`, `ground_key(crs, bbox, *, snap_m=GROUND_SNAP_M) -> str`, `ratings_from_registry(registry) -> dict[tuple[str, str], str]`, `first_wins_key(row, ratings) -> tuple`, `apply_geographic_dedup(rows, *, ratings) -> tuple[CropCandidate, ...]`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_dedup.py`:

```python
"""Dedup stage 1: geographic (design D4).

    python -m pytest data/aerial/tests/test_corpus_dedup.py -v
"""
from __future__ import annotations

import dataclasses
from datetime import date

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.corpus.dedup import (
    GROUND_SNAP_M, RATING_ORDER, apply_geographic_dedup, first_wins_key,
    ground_key,
)
from data.aerial.types import Provenance

# The same ground, expressed in two projected CRSs (verified with
# rasterio.warp.transform_bounds, 2026-07-30).
BBOX_3794 = (460_800.0, 100_352.0, 461_824.0, 101_376.0)
BBOX_32633 = (460_811.7611764525, 5_098_821.741494745,
              461_835.45394572103, 5_099_845.434264031)


def _prov(source_id="si_dof", product_id="dof050"):
    return Provenance(source_id=source_id, product_id=product_id, route_id="r",
                      tile_id="t", native_window=(0, 0, 2048, 2048), level=None,
                      transform=(0.5, 0.0, 460_800.0, 0.0, -0.5, 101_376.0),
                      crs="EPSG:3794", source_file_sha256=None,
                      licence_ref="lic@2026-07-29", route_rendered=False,
                      delivered_gsd_m=0.5)


def _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794, crs="EPSG:3794",
         source_id="si_dof", product_id="dof050", native_gsd_m=0.5,
         start=date(2023, 5, 4), qc_status="pass", qc_reasons=()):
    return CropCandidate(
        crop_id=crop_id, source_id=source_id, product_id=product_id, route_id="r",
        tile_id="t", block="si_neighbours", provider="GURS",
        survey_id="s", admin_region="SI-osrednjeslovenska", crs=crs, bbox=bbox,
        centroid_lonlat=(14.5, 46.05), spatial_cell_id="epsg3794_10000_46_10",
        split_block_id="epsg3794_20000_23_5",
        geo_identity=f"{crs}|{bbox}|{start}", canonical_crop_hash="c" * 64,
        native_gsd_m=native_gsd_m, delivered_gsd_m=native_gsd_m,
        acquired_start=start, acquired_end=start, acquired_precision="day",
        valid_fraction=1.0, qc_status=qc_status, qc_reasons=qc_reasons,
        quality_score=0.5 if qc_status == "pass" else 0.0, dedup_group="",
        dedup_survivor=False,
        # the date is in the path so two vintages of one cell are two files,
        # which is also what makes the dedup output totally ordered
        png_path=f"crops/{crop_id}_{start.isoformat()}.png",
        provenance=_prov(source_id, product_id), licence_ref="lic@2026-07-29",
        route_rendered=False)


RATINGS = {("si_dof", "dof050"): "preferred",
           ("ch_swisstopo", "swissimage"): "good"}


def test_rating_order_is_the_registry_order():
    assert RATING_ORDER["preferred"] < RATING_ORDER["good"] \
        < RATING_ORDER["fallback"] < RATING_ORDER["unsuitable"]


def test_ground_key_is_crs_agnostic_for_the_same_ground():
    """D4: geo_identity is metre-based but CRS-scoped; the ground key
    normalises through one global equal-area CRS so a Slovenian and an
    Italian tile over the same karst collapse."""
    assert ground_key("EPSG:3794", BBOX_3794) == ground_key("EPSG:32633", BBOX_32633)


def test_ground_key_separates_ground_a_kilometre_apart():
    shifted = (BBOX_3794[0] + 2000.0, BBOX_3794[1],
               BBOX_3794[2] + 2000.0, BBOX_3794[3])
    assert ground_key("EPSG:3794", BBOX_3794) != ground_key("EPSG:3794", shifted)


def test_ground_snap_is_the_declared_value():
    assert GROUND_SNAP_M == 64.0


def test_first_wins_orders_by_rating_then_finer_gsd_then_id():
    a = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.5)
    b = _row(crop_id="dof050__epsg3794__451_98", native_gsd_m=0.25,
             bbox=(461_824.0, 100_352.0, 462_848.0, 101_376.0))
    assert first_wins_key(b, RATINGS) < first_wins_key(a, RATINGS)


def test_identical_geo_identity_collapses_to_one_survivor():
    a = _row()
    b = dataclasses.replace(a, crop_id="dof050__epsg3794__450_98",
                            png_path="crops/other.png")
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len(out) == 2
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_two_vintages_of_the_same_ground_collapse():
    """Different dates give different geo_identity but the same ground; a
    quota on UNIQUE ground must not count both."""
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_the_preferred_product_wins():
    good = _row(crop_id="swissimage__epsg3794__450_98", source_id="ch_swisstopo",
                product_id="swissimage", native_gsd_m=0.1)
    preferred = _row()
    out = apply_geographic_dedup([good, preferred], ratings=RATINGS)
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.source_id == "si_dof"


def test_a_finer_native_gsd_breaks_a_rating_tie():
    coarse = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.5)
    fine = _row(crop_id="dof050__epsg3794__450_98", native_gsd_m=0.25,
                start=date(2021, 4, 1))
    out = apply_geographic_dedup([coarse, fine], ratings=RATINGS)
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.native_gsd_m == 0.25


def test_distinct_ground_stays_distinct():
    a = _row()
    b = _row(crop_id="dof050__epsg3794__460_98",
             bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len({r.dedup_group for r in out}) == 2
    assert all(r.dedup_survivor for r in out)


def test_rejected_rows_are_grouped_not_dropped():
    """Design §5 invariant 5: the rejection and its reason survive dedup."""
    a = _row()
    b = _row(crop_id="dof050__epsg3794__460_98",
             bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0),
             qc_status="reject", qc_reasons=("cloud",))
    out = apply_geographic_dedup([a, b], ratings=RATINGS)
    assert len(out) == 2
    rejected = [r for r in out if r.qc_status == "reject"][0]
    assert rejected.qc_reasons == ("cloud",)
    assert rejected.dedup_group != ""


def test_dedup_is_independent_of_input_order():
    rows = [_row(start=date(2020, 6, 1)), _row(start=date(2023, 5, 4)),
            _row(crop_id="dof050__epsg3794__460_98",
                 bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    forward = apply_geographic_dedup(rows, ratings=RATINGS)
    backward = apply_geographic_dedup(list(reversed(rows)), ratings=RATINGS)
    assert forward == backward


def test_every_row_gets_a_group():
    rows = [_row(), _row(crop_id="dof050__epsg3794__460_98",
                         bbox=(471_040.0, 100_352.0, 472_064.0, 101_376.0))]
    out = apply_geographic_dedup(rows, ratings=RATINGS)
    assert all(r.dedup_group for r in out)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_dedup.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.dedup'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/dedup.py`:

```python
"""Duplicate detection, before selection (design D4).

Dedup MUST precede selection: quotas are quotas on UNIQUE ground, so deduping
afterwards would silently under-fill every cell it touched.

Stage 1, here, is geographic and uses two keys.

  * `geo_identity` (Phase 0, §7.3) - location AND acquisition window. It
    collapses a crop re-ingested through a second route, or cut on two
    lattices, into one identity.
  * `ground_key` - location only, normalised through ONE global equal-area
    metric CRS (EPSG:6933) and snapped. `geo_identity` is CRS-scoped by
    construction, so two providers over the same border karst, or two vintages
    of one country, have different `geo_identity` values but the same ground.
    A quota on unique ground must not count both.

Rows are never dropped. Every row keeps its reason and its metadata and is
annotated with `dedup_group` and `dedup_survivor`; selection reads the flag.
First-wins order is `training_suitability.rating`, then finer native GSD, then
crop id - the last purely so the survivor is deterministic.
"""
from __future__ import annotations

import dataclasses
import hashlib
from typing import Mapping, Sequence

from rasterio.warp import transform_bounds

from data.aerial.corpus.candidate import CropCandidate

RATING_ORDER = {"preferred": 0, "good": 1, "fallback": 2, "unsuitable": 3}

# EPSG:6933 (WGS 84 / NSIDC EASE-Grid 2.0 Global) is metric, equal-area and
# global - no zones - so one snap distance means the same thing everywhere.
GROUND_KEY_CRS = "EPSG:6933"
# 64 m: coarse enough to absorb lattice offsets between two providers, fine
# enough that two genuinely adjacent 1024 m crops never collide. Shifts below
# this are stage 2's job (design D4).
GROUND_SNAP_M = 64.0


class UnionFind:
    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def add(self, item: str) -> None:
        self._parent.setdefault(item, item)

    def find(self, item: str) -> str:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[item] != root:
            self._parent[item], item = root, self._parent[item]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[max(ra, rb)] = min(ra, rb)


def ground_key(crs: str, bbox: tuple[float, float, float, float], *,
               snap_m: float = GROUND_SNAP_M) -> str:
    xmin, ymin, xmax, ymax = transform_bounds(crs, GROUND_KEY_CRS, *bbox)
    snapped = tuple(int(round(v / snap_m)) for v in (xmin, ymin, xmax, ymax))
    return hashlib.sha256(f"{GROUND_KEY_CRS}|{snapped}".encode()).hexdigest()


def ratings_from_registry(registry) -> dict[tuple[str, str], str]:
    return {(s.id, p.id): p.training_suitability.rating
            for s in registry.sources for p in s.products}


def first_wins_key(row: CropCandidate,
                   ratings: Mapping[tuple[str, str], str]) -> tuple:
    rating = ratings.get((row.source_id, row.product_id), "unsuitable")
    return (RATING_ORDER.get(rating, len(RATING_ORDER)), row.native_gsd_m, row.crop_id)


def _annotate(rows: Sequence[CropCandidate], uf: UnionFind, member_key,
              ratings: Mapping[tuple[str, str], str]) -> tuple[CropCandidate, ...]:
    """Assign each row its group's survivor id and the survivor flag."""
    groups: dict[str, list[CropCandidate]] = {}
    for row in rows:
        groups.setdefault(uf.find(member_key(row)), []).append(row)

    out: list[CropCandidate] = []
    for members in groups.values():
        winner = min(members, key=lambda r: first_wins_key(r, ratings))
        for row in members:
            out.append(dataclasses.replace(
                row, dedup_group=winner.crop_id,
                dedup_survivor=row is winner))
    out.sort(key=lambda r: (r.crop_id, r.png_path))
    return tuple(out)


def apply_geographic_dedup(rows: Sequence[CropCandidate], *,
                           ratings: Mapping[tuple[str, str], str]
                           ) -> tuple[CropCandidate, ...]:
    """Union rows that share either identity key, then flag one survivor per
    group. Deterministic and order-independent: the union is symmetric and the
    survivor is chosen by `first_wins_key`, not by arrival."""
    rows = list(rows)
    uf = UnionFind()
    by_geo: dict[str, str] = {}
    by_ground: dict[str, str] = {}

    for row in rows:
        member = f"{row.crop_id}|{row.png_path}"
        uf.add(member)
        for book, key in ((by_geo, row.geo_identity),
                          (by_ground, ground_key(row.crs, row.bbox))):
            if key in book:
                uf.union(book[key], member)
            else:
                book[key] = member

    return _annotate(rows, uf, lambda r: f"{r.crop_id}|{r.png_path}", ratings)
```

Note: the union-find member key is `crop_id|png_path`, not `crop_id`, because two rows can legitimately share a crop id (the same lattice cell reached through two products with the same id is refused by `assert_unique_product_ids`, but the same cell re-ingested to a second path in a test or a re-run is not). `png_path` makes the member unique without changing any semantics.

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_dedup.py -q`
Expected: PASS, 13 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 13.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/dedup.py data/aerial/tests/test_corpus_dedup.py
git commit -m "corpus: geographic dedup on geo_identity plus a global ground key (D4 stage 1)"
```

---

### Task 11: `dedup.py` — perceptual dedup (D4, stage 2)

**Files:**
- Modify: `data/aerial/corpus/dedup.py` (append)
- Test: `data/aerial/tests/test_corpus_dedup.py` (append)

**Interfaces:**
- Consumes: Task 10's `UnionFind`, `first_wins_key`, `apply_geographic_dedup`.
- Produces: `PHASH_BANDS = 4`, `PHASH_MAX_DISTANCE = 6`, `EMBED_COSINE_THRESHOLD = 0.985`, `phash_for(rgb) -> int`, `hamming(a, b) -> int`, `phash_buckets(hashes) -> dict`, `default_embedding(rgb) -> np.ndarray`, `cosine(a, b) -> float`, `png_loader(out_root) -> Callable[[CropCandidate], np.ndarray]`, `apply_perceptual_dedup(rows, *, ratings, image_loader, embed=default_embedding, phash_max_distance=PHASH_MAX_DISTANCE, cosine_threshold=EMBED_COSINE_THRESHOLD) -> tuple[CropCandidate, ...]`, `dedup(rows, *, ratings, image_loader, embed=default_embedding) -> tuple[CropCandidate, ...]`.

- [ ] **Step 1: Write the failing test**

Append to `data/aerial/tests/test_corpus_dedup.py`:

```python
# ── stage 2: perceptual ───────────────────────────────────────────────────────
import io  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from data.aerial.corpus.dedup import (  # noqa: E402
    EMBED_COSINE_THRESHOLD, PHASH_MAX_DISTANCE, cosine, default_embedding, dedup,
    hamming, phash_for,
)

M = 128


def _scene_a():
    y, x = np.mgrid[0:M, 0:M].astype(np.float64)
    base = 110.0 + 40.0 * np.sin(x / 9.0) + 30.0 * np.cos(y / 13.0)
    return np.clip(np.stack([base + 15.0, base, base - 15.0], axis=2),
                   0, 255).astype(np.uint8)


def _scene_b():
    y, x = np.mgrid[0:M, 0:M].astype(np.float64)
    base = 90.0 + 55.0 * np.sin(y / 4.0) * np.cos(x / 31.0)
    return np.clip(np.stack([base - 20.0, base + 25.0, base], axis=2),
                   0, 255).astype(np.uint8)


def _jpeg(img, quality=30):
    buf = io.BytesIO()
    Image.fromarray(img, mode="RGB").save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    return np.asarray(Image.open(buf).convert("RGB"))


def test_hamming_counts_differing_bits():
    assert hamming(0b1011, 0b1001) == 1
    assert hamming(0, 0xFFFF_FFFF_FFFF_FFFF) == 64


def test_phash_of_a_recompressed_copy_is_close():
    assert hamming(phash_for(_scene_a()), phash_for(_jpeg(_scene_a()))) \
        <= PHASH_MAX_DISTANCE


def test_phash_of_a_different_scene_is_far():
    assert hamming(phash_for(_scene_a()), phash_for(_scene_b())) > PHASH_MAX_DISTANCE


def test_the_default_embedding_is_deterministic_and_unit_length():
    e1, e2 = default_embedding(_scene_a()), default_embedding(_scene_a())
    assert np.allclose(e1, e2)
    assert abs(float(np.linalg.norm(e1)) - 1.0) < 1e-9


def test_cosine_of_an_image_with_itself_is_one():
    e = default_embedding(_scene_a())
    assert abs(cosine(e, e) - 1.0) < 1e-9


def test_cosine_separates_two_different_scenes():
    assert cosine(default_embedding(_scene_a()),
                  default_embedding(_scene_b())) < EMBED_COSINE_THRESHOLD


def _pair_on_different_ground(img_a, img_b):
    """Two crops far enough apart that stage 1 cannot merge them, so only the
    perceptual stage can."""
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    return [a, b], {a.png_path: img_a, b.png_path: img_b}


def test_a_recompressed_copy_of_distant_ground_is_a_perceptual_duplicate():
    rows, images = _pair_on_different_ground(_scene_a(), _jpeg(_scene_a()))
    out = dedup(rows, ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    assert len({r.dedup_group for r in out}) == 1
    assert sum(r.dedup_survivor for r in out) == 1


def test_two_different_scenes_stay_separate():
    rows, images = _pair_on_different_ground(_scene_a(), _scene_b())
    out = dedup(rows, ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    assert len({r.dedup_group for r in out}) == 2
    assert all(r.dedup_survivor for r in out)


def test_perceptual_merging_keeps_the_better_rated_survivor():
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="swissimage__epsg3794__700_98", source_id="ch_swisstopo",
             product_id="swissimage",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _jpeg(_scene_a())}
    out = dedup([b, a], ratings=RATINGS, image_loader=lambda r: images[r.png_path])
    survivor = [r for r in out if r.dedup_survivor][0]
    assert survivor.source_id == "si_dof"


def test_both_stages_run_and_every_row_survives_as_a_row():
    a = _row(start=date(2020, 6, 1))
    b = _row(start=date(2023, 5, 4))
    c = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _scene_a(),
              c.png_path: _scene_b()}
    out = dedup([a, b, c], ratings=RATINGS,
                image_loader=lambda r: images[r.png_path])
    assert len(out) == 3
    assert sum(r.dedup_survivor for r in out) == 2   # one geographic pair + one
    assert all(r.dedup_group for r in out)


def test_perceptual_dedup_is_order_independent():
    a = _row(crop_id="dof050__epsg3794__450_98", bbox=BBOX_3794)
    b = _row(crop_id="dof050__epsg3794__700_98",
             bbox=(716_800.0, 100_352.0, 717_824.0, 101_376.0))
    images = {a.png_path: _scene_a(), b.png_path: _jpeg(_scene_a())}
    loader = lambda r: images[r.png_path]      # noqa: E731
    assert dedup([a, b], ratings=RATINGS, image_loader=loader) == \
        dedup([b, a], ratings=RATINGS, image_loader=loader)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_dedup.py -q`
Expected: FAIL — `ImportError: cannot import name 'phash_for' from 'data.aerial.corpus.dedup'`

- [ ] **Step 3: Write the implementation**

Append to `data/aerial/corpus/dedup.py`:

```python
# ── stage 2: perceptual ───────────────────────────────────────────────────────
from pathlib import Path  # noqa: E402
from typing import Callable  # noqa: E402

import imagehash  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

PHASH_BITS = 64
# Multi-index hashing: two hashes within PHASH_MAX_DISTANCE of each other must
# agree exactly on at least one of PHASH_BANDS equal slices (pigeonhole), so
# bucketing on the slices finds every true near-pair without comparing all
# pairs. At 85,000 candidates the all-pairs alternative is 3.6e9 comparisons.
PHASH_BANDS = 4
PHASH_MAX_DISTANCE = 6
# Deliberately high: an embedding pair is only ever tested when the pHash
# pre-filter already called it near-identical, so this threshold decides
# between "near-identical" and "identical enough to be one crop".
EMBED_COSINE_THRESHOLD = 0.985

EMBED_GRID = 3
EMBED_COLOUR_BINS = 8
EMBED_ORIENTATION_BINS = 8


def phash_for(rgb: np.ndarray) -> int:
    return int(str(imagehash.phash(Image.fromarray(rgb, mode="RGB"))), 16)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def phash_buckets(hashes: dict) -> dict:
    """member -> hash, inverted to (band index, band value) -> [members]."""
    width = PHASH_BITS // PHASH_BANDS
    mask = (1 << width) - 1
    out: dict = {}
    for member, h in hashes.items():
        for i in range(PHASH_BANDS):
            out.setdefault((i, (h >> (i * width)) & mask), []).append(member)
    return out


def default_embedding(rgb: np.ndarray) -> np.ndarray:
    """A deterministic, model-free crop descriptor: per-cell colour histograms
    plus a gradient-orientation histogram, on a 3x3 spatial grid, L2
    normalised.

    Model-free on purpose. Ingest must run offline and reproducibly, and the
    labelling plan owns RemoteCLIP; any embedding with this signature can be
    substituted through `dedup(..., embed=...)` without touching this module.
    """
    a = rgb.astype(np.float64)
    l = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    gy, gx = np.gradient(l)
    orientation = (np.arctan2(gy, gx) + np.pi) / (2 * np.pi)  # 0..1
    magnitude = np.hypot(gx, gy)

    h, w = l.shape
    parts: list[np.ndarray] = []
    ys = np.linspace(0, h, EMBED_GRID + 1).astype(int)
    xs = np.linspace(0, w, EMBED_GRID + 1).astype(int)
    for iy in range(EMBED_GRID):
        for ix in range(EMBED_GRID):
            cell = a[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1], :]
            for c in range(3):
                hist, _ = np.histogram(cell[..., c], bins=EMBED_COLOUR_BINS,
                                       range=(0.0, 256.0))
                parts.append(hist.astype(np.float64))
            o = orientation[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1]]
            m = magnitude[ys[iy]:ys[iy + 1], xs[ix]:xs[ix + 1]]
            hist, _ = np.histogram(o, bins=EMBED_ORIENTATION_BINS, range=(0.0, 1.0),
                                   weights=m)
            parts.append(hist.astype(np.float64))

    vec = np.concatenate(parts)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def png_loader(out_root) -> Callable[[CropCandidate], np.ndarray]:
    root = Path(out_root)

    def load(row: CropCandidate) -> np.ndarray:
        with Image.open(root / row.png_path) as im:
            return np.asarray(im.convert("RGB"))

    return load


def apply_perceptual_dedup(rows: Sequence[CropCandidate], *,
                           ratings: Mapping[tuple[str, str], str],
                           image_loader,
                           embed=default_embedding,
                           phash_max_distance: int = PHASH_MAX_DISTANCE,
                           cosine_threshold: float = EMBED_COSINE_THRESHOLD
                           ) -> tuple[CropCandidate, ...]:
    """Merge stage-1 groups whose SURVIVORS are perceptually the same crop.

    Only survivors are hashed and embedded: a stage-1 non-survivor is already
    accounted for, and re-comparing it would cost 1.7x the work for no new
    information. When two groups merge, every member of both is re-pointed at
    the merged group's single survivor.
    """
    rows = list(rows)
    members: dict[str, list[CropCandidate]] = {}
    for row in rows:
        members.setdefault(row.dedup_group, []).append(row)

    representatives = {gid: min(group, key=lambda r: first_wins_key(r, ratings))
                       for gid, group in members.items()}
    hashes = {gid: phash_for(image_loader(rep))
              for gid, rep in representatives.items()}

    uf = UnionFind()
    for gid in members:
        uf.add(gid)
    embeddings: dict[str, np.ndarray] = {}
    for bucket in phash_buckets(hashes).values():
        for i, a in enumerate(sorted(bucket)):
            for b in sorted(bucket)[i + 1:]:
                if uf.find(a) == uf.find(b):
                    continue
                if hamming(hashes[a], hashes[b]) > phash_max_distance:
                    continue
                for gid in (a, b):
                    if gid not in embeddings:
                        embeddings[gid] = embed(image_loader(representatives[gid]))
                if cosine(embeddings[a], embeddings[b]) >= cosine_threshold:
                    uf.union(a, b)

    return _annotate(rows, uf, lambda r: r.dedup_group, ratings)


def dedup(rows: Sequence[CropCandidate], *,
          ratings: Mapping[tuple[str, str], str], image_loader,
          embed=default_embedding) -> tuple[CropCandidate, ...]:
    """Both stages, in the order design D4 requires: geographic, then
    perceptual over the geographic survivors."""
    return apply_perceptual_dedup(
        apply_geographic_dedup(rows, ratings=ratings),
        ratings=ratings, image_loader=image_loader, embed=embed)
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_dedup.py -q`
Expected: PASS, 24 passed (13 from Task 10 plus 11).

If `test_phash_of_a_different_scene_is_far` or `test_cosine_separates_two_different_scenes` fails, change the two synthetic scenes so they differ more, not the thresholds: the thresholds are the shipped contract and moving them changes what the corpus considers a duplicate.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 11.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/dedup.py data/aerial/tests/test_corpus_dedup.py
git commit -m "corpus: perceptual dedup, pHash bucketing then embedding cosine (D4 stage 2)"
```

---

### Task 12: `ingest.py` — pool → fetch → QC → dedup → one Parquet table

This is the deliverable the selection/labelling plan consumes: `candidates.parquet` plus the PNGs, plus a machine-readable ingest report naming every refusal, every fetch rejection and every QC rejection reason.

**Files:**
- Create: `data/aerial/corpus/ingest.py`
- Test: `data/aerial/tests/test_corpus_ingest.py`

**Interfaces:**
- Consumes: `plan_pool.build_pool`, `pool_targets`, `DEFAULT_POOL_CAPS`; `fetch.fetch_pool`, `registry_driver_factory`, `DEFAULT_WORKERS`, `load_rgb`, `load_valid_mask`; `qc.run_qc`, `QC_REASONS`, `QC_GAPS`; `dedup.dedup`, `ratings_from_registry`, `png_loader`; `candidate.write_parquet`, `read_parquet`.
- Produces: `CANDIDATES_FILENAME = "candidates.parquet"`, `REPORT_FILENAME = "ingest_report.json"`, `IngestResult`, `qc_candidates(records, *, out_root) -> tuple[CropCandidate, ...]`, `run_ingest(...) -> IngestResult`, `write_ingest_report(result, path) -> Path`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_ingest.py`:

```python
"""End-to-end ingest: pool -> fetch -> QC -> dedup -> Parquet.

Offline: the tiles are real GeoTIFFs in tmp_path, read through CogRaster with
a local transport stub.

    python -m pytest data/aerial/tests/test_corpus_ingest.py -v
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import rasterio
from rasterio.transform import from_origin

from data.aerial.corpus.attribution import CentroidRegion
from data.aerial.corpus.candidate import read_parquet
from data.aerial.corpus.ingest import (
    CANDIDATES_FILENAME, REPORT_FILENAME, run_ingest,
)
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source,
)
from data.aerial.types import SourceTile

CRS = "EPSG:3794"
TILE_BBOX = (460_800.0, 100_352.0, 462_848.0, 101_376.0)   # exactly two crops


class _LocalTransport:
    name = "local"

    def open_path(self, href):
        return href

    def get(self, href, *, byte_range=None, timeout=60.0):
        raise AssertionError("no network in tests")


def _smooth_tif(path, w=2048, h=1024):
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    base = (110.0 + 35.0 * np.sin(x / 21.0) + 28.0 * np.cos(y / 17.0)
            + 9.0 * np.sin((x + y) / 6.0))
    base = base + np.random.default_rng(2).normal(0.0, 2.0, size=(h, w))
    bands = [np.clip(base + 10.0, 0, 255), np.clip(base, 0, 255),
             np.clip(base - 10.0, 0, 255)]
    with rasterio.open(path, "w", driver="GTiff", height=h, width=w, count=3,
                       dtype="uint8", crs=CRS,
                       transform=from_origin(TILE_BBOX[0], TILE_BBOX[3], 1.0, 1.0)) as dst:
        for i, b in enumerate(bands):
            dst.write(b.astype(np.uint8), i + 1)
    return str(path)


def _registry():
    rights = {n: {"decision": "allow", "evidence": ["ev"], "reviewed_on": "2026-07-29"}
              for n in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "(c) Test"}, rights=rights)
    route = AccessRoute(id="cog", rendered=False, verification="verified_2026-07-29",
                        delivered_gsd_m=1.0,
                        discovery={"driver": "stac", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "cog"})
    prod = Product(id="dof050", geometry="ortho", native_gsd_m={"min": 1.0, "max": 1.0},
                   bands=["R", "G", "B"], bit_depth=8,
                   compression={"codec": "deflate", "lossy": False},
                   licence="lic@2026-07-29",
                   acquisition={"level": "tile", "precision": "day",
                                "provenance": "ttn5_formula"},
                   training_suitability={"rating": "preferred", "reasons": ["x"]},
                   access_routes=[route])
    return Registry(licences={"lic": lic},
                    sources=[Source(id="si_dof", name="GURS", block="si_neighbours",
                                    countries=["SI"], products=[prod])])


def _store(tmp_path):
    store = ProbeStore(tmp_path / "probes")
    store.write(ProbeRecord(
        run_id="run_1", source_id="si_dof", product_id="dof050", route_id="cog",
        started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


def _boundaries():
    return CentroidRegion({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "osrednjeslovenska"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[-180.0, -85.0], [180.0, -85.0], [180.0, 85.0], [-180.0, 85.0],
              [-180.0, -85.0]]]}}]}, property_name="name")


def _tiles(href):
    return [SourceTile(source_id="si_dof", product_id="dof050", tile_id="t000",
                       bbox=TILE_BBOX, tile_crs=CRS, native_gsd_m=1.0,
                       acquired_start=date(2023, 5, 4), acquired_end=date(2023, 5, 4),
                       acquired_precision="day", href=href)]


def _run(tmp_path, out_root=None):
    href = _smooth_tif(tmp_path / "src.tif")
    return run_ingest(
        registry=_registry(), probe_store=_store(tmp_path),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": 5}, seed=7, boundaries=_boundaries(),
        out_root=out_root or (tmp_path / "corpus"),
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)


def test_ingest_writes_a_parquet_table_of_candidates(tmp_path):
    res = _run(tmp_path)
    assert res.parquet_path.name == CANDIDATES_FILENAME
    rows = read_parquet(res.parquet_path)
    assert len(rows) == 2
    assert {r.crop_id for r in rows} == {"dof050__epsg3794__450_98",
                                         "dof050__epsg3794__451_98"}


def test_every_candidate_carries_its_refetch_record(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    for r in rows:
        assert r.provenance.tile_id == "t000"
        assert r.provenance.licence_ref == "lic@2026-07-29"
        assert len(r.provenance.transform) == 6


def test_every_candidate_is_qc_scored_and_dedup_grouped(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    for r in rows:
        assert r.qc_status in ("pass", "reject")
        assert (r.qc_reasons == ()) == (r.qc_status == "pass")
        assert r.dedup_group != ""
    assert any(r.dedup_survivor for r in rows)


def test_a_clean_synthetic_crop_passes_qc(tmp_path):
    rows = read_parquet(_run(tmp_path).parquet_path)
    passing = [r for r in rows if r.qc_status == "pass"]
    assert passing, {r.crop_id: r.qc_reasons for r in rows}
    assert all(0.0 < r.quality_score <= 1.0 for r in passing)


def test_the_report_names_every_refusal_and_rejection_reason(tmp_path):
    res = _run(tmp_path)
    payload = json.loads(res.report_path.read_text())
    assert res.report_path.name == REPORT_FILENAME
    for key in ("pool_refusals", "cap_binds", "shortfalls", "fetch_rejections",
                "qc_rejections", "qc_gaps", "counts"):
        assert key in payload
    assert payload["counts"]["candidates"] == 2
    assert any("watermark" in g.lower() for g in payload["qc_gaps"])


def test_ingest_is_resumable_and_reproducible(tmp_path):
    root = tmp_path / "corpus"
    first = _run(tmp_path, out_root=root)
    second = _run(tmp_path, out_root=root)
    assert second.fetch.written == 0 and second.fetch.skipped == 2
    assert read_parquet(first.parquet_path) == read_parquet(second.parquet_path)


def test_nothing_from_an_ungated_product_reaches_the_table(tmp_path):
    """The gate is called at pool construction; a product with no probe
    record contributes no rows at all."""
    href = _smooth_tif(tmp_path / "src.tif")
    res = run_ingest(
        registry=_registry(), probe_store=ProbeStore(tmp_path / "empty"),
        tiles_by_product={("si_dof", "dof050"): _tiles(href)},
        targets={"si_neighbours": 5}, seed=7, boundaries=_boundaries(),
        out_root=tmp_path / "corpus",
        driver_for=lambda e: (CogRaster(), _LocalTransport()), workers=2)
    assert read_parquet(res.parquet_path) == ()
    assert res.pool.refusals
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_ingest.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.ingest'`

- [ ] **Step 3: Write the implementation**

Create `data/aerial/corpus/ingest.py`:

```python
"""One run of the ingest half: pool -> fetch -> QC -> dedup -> Parquet.

The output is what the selection/labelling half consumes: `candidates.parquet`
(one `CropCandidate` per candidate crop, rejections included), the crop PNGs,
and `ingest_report.json` naming every pool refusal, every cap that bound,
every fetch rejection reason and every QC rejection reason.

Nothing here decides what ships. Selection is a separate stage over this
table (design §1).
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from data.aerial.corpus.candidate import CropCandidate, write_parquet
from data.aerial.corpus.dedup import dedup, png_loader, ratings_from_registry
from data.aerial.corpus.fetch import (
    DEFAULT_WORKERS, FetchReport, IngestRecord, fetch_pool, load_rgb,
    load_valid_mask, registry_driver_factory,
)
from data.aerial.corpus.plan_pool import (
    DEFAULT_POOL_CAPS, PoolCaps, PoolResult, build_pool, pool_targets,
)
from data.aerial.corpus.qc import QC_GAPS, run_qc
from data.aerial.gate import DEFAULT_USES
from data.aerial.sources.schema import Registry

CANDIDATES_FILENAME = "candidates.parquet"
REPORT_FILENAME = "ingest_report.json"


@dataclass(frozen=True)
class IngestResult:
    pool: PoolResult
    fetch: FetchReport
    candidates: tuple[CropCandidate, ...]
    qc_rejections: dict
    parquet_path: Path
    report_path: Path


def qc_candidates(records: Sequence[IngestRecord], *,
                  out_root: Path) -> tuple[CropCandidate, ...]:
    """Run the full §9 check suite over every ingested crop and turn each into
    a `CropCandidate`. Dedup fields are left blank for the dedup stage."""
    out: list[CropCandidate] = []
    for record in records:
        rgb = load_rgb(out_root, record)
        valid = load_valid_mask(out_root, record)
        verdict = run_qc(rgb, valid, geometry=record.geometry,
                         provenance=record.provenance, bbox=record.bbox)
        out.append(record.to_candidate(
            qc_status=verdict.status, qc_reasons=verdict.reasons,
            quality_score=verdict.score, dedup_group="", dedup_survivor=False))
    return tuple(out)


def write_ingest_report(result: IngestResult, path: Path) -> Path:
    payload = {
        "pool_refusals": [{"source_id": r.source_id, "product_id": r.product_id,
                           "reason": r.reason} for r in result.pool.refusals],
        "cap_binds": dict(result.pool.cap_binds),
        "shortfalls": dict(result.pool.shortfalls),
        "fetch_rejections": dict(result.fetch.rejections),
        "qc_rejections": dict(result.qc_rejections),
        "qc_gaps": list(QC_GAPS),
        "counts": {
            "pool_entries": len(result.pool.entries),
            "fetch_written": result.fetch.written,
            "fetch_skipped": result.fetch.skipped,
            "fetch_rejected": result.fetch.rejected,
            "candidates": len(result.candidates),
            "qc_pass": sum(1 for c in result.candidates if c.qc_status == "pass"),
            "dedup_survivors": sum(1 for c in result.candidates if c.dedup_survivor),
        },
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def run_ingest(*, registry: Registry, probe_store, tiles_by_product,
               out_root: Path, seed: int,
               targets: Mapping[str, int] | None = None,
               caps: PoolCaps = DEFAULT_POOL_CAPS,
               boundaries=None, driver_for=None,
               workers: int = DEFAULT_WORKERS,
               uses: Sequence[str] = DEFAULT_USES) -> IngestResult:
    out_root = Path(out_root)
    pool = build_pool(registry=registry, probe_store=probe_store,
                      tiles_by_product=tiles_by_product,
                      targets=dict(targets) if targets is not None else pool_targets(),
                      seed=seed, caps=caps, boundaries=boundaries, uses=uses)

    if driver_for is None:
        driver_for = registry_driver_factory(registry)
    report = fetch_pool(pool.entries, driver_for=driver_for, out_root=out_root,
                        workers=workers)

    candidates = qc_candidates(report.records, out_root=out_root)
    candidates = dedup(candidates, ratings=ratings_from_registry(registry),
                       image_loader=png_loader(out_root))

    qc_rejections = Counter(reason for c in candidates for reason in c.qc_reasons)
    parquet_path = write_parquet(candidates, out_root / CANDIDATES_FILENAME)
    result = IngestResult(pool=pool, fetch=report, candidates=candidates,
                          qc_rejections=dict(qc_rejections),
                          parquet_path=parquet_path,
                          report_path=out_root / REPORT_FILENAME)
    write_ingest_report(result, result.report_path)
    return result
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_ingest.py -q`
Expected: PASS, 7 passed.

If `test_a_clean_synthetic_crop_passes_qc` fails, the assertion prints the
per-crop reasons. Read them: the fixture is a smooth, textured, correlated-
channel frame that every §9 check is calibrated to accept, so a failure means
either a check is mis-calibrated (fix the check, with the measured value in
the commit message) or the fixture is not as clean as intended (fix the
fixture). Do not loosen a threshold to make this pass.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 7.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/ingest.py data/aerial/tests/test_corpus_ingest.py
git commit -m "corpus: end-to-end ingest to candidates.parquet with a full rejection report"
```

---

### Task 13: Group work by source tile, and cache whole-file reads

`GeoTiffFileRaster` (Wave A Task 8, commit `51cbaaa`) is a **whole-file** driver: every `read_native` downloads the entire source sheet whatever window it is asked for. Slovenia's native route returns a **113 MB** GeoTIFF per sheet, and a sheet covers 6.75 km² ≈ **6 crops**. Task 7's `fetch_pool` dispatches one work item per crop, so it would refetch that sheet once per crop — roughly **1 TB of redundant transfer for ~19 GB of real data** on the `si_neighbours` block alone.

Two mechanisms, in this order of importance:

1. **Order the work by source tile.** `fetch_pool` groups entries by tile key and submits one work item per *group*, so every crop from one tile is cut from a single read. Because `lattice.crop_cells_within` only ever emits cells fully inside one tile, each crop belongs to exactly one tile, so grouping alone makes "one fetch per tile" a guarantee rather than a cache-timing gamble.
2. **A byte-bounded LRU cache with single-flight**, keyed on the tile, for the cases grouping cannot cover: a resumed run, a second product or route over the same sheet, and any caller using `fetch_crop` directly.

The cache lives in the fetch loop and dispatches on `raster.name`, which the `RasterDriver` protocol already requires. No driver learns about it, and range-read drivers (`cog`, `wms_getmap`, `wmts_tile`) are never routed through it — they already fetch only the window, and forcing a whole-sheet read on them would make things worse, not better.

**The byte bound is `DEFAULT_CACHE_BYTES = 2 GiB`, and it counts DECODED bytes** (`pixels.nbytes + valid.nbytes`), not download bytes, because decoded arrays are what occupy RAM. Justification: one SI DOF sheet is 6.75 km² at 0.5 m = 27.0 Mpx, which decodes to 81 MB of `uint8` RGB plus a 27 MB `bool` valid mask ≈ **108 MB resident**. At `DEFAULT_WORKERS = 8` at most eight sheets are being cut from at once ≈ **0.85 GiB**. 2 GiB leaves room for roughly ten further resident sheets, so a worker starting its next tile never evicts a sheet another worker is still cutting from, while staying well inside an 8 GB node's budget alongside numpy's own working buffers. An entry count would be meaningless here: 8 entries is 0.85 GiB of DOF sheets but under 2 MB of small WMS tiles.

**Files:**
- Create: `data/aerial/corpus/tile_cache.py`
- Modify: `data/aerial/corpus/fetch.py` (`fetch_crop` gains `tile_cache`; `fetch_pool` groups by tile; `FETCH_REJECT_REASONS` gains `tile_window_error`; `FetchReport` gains `cache_stats`)
- Modify: `data/aerial/corpus/ingest.py` (`write_ingest_report` publishes `cache_stats`)
- Test: `data/aerial/tests/test_corpus_tile_cache.py`, plus additions to `data/aerial/tests/test_corpus_fetch.py`

**Interfaces:**
- Consumes: `types.NativeRead`, `NativeRequest`, `Provenance`.
- Produces: `DEFAULT_CACHE_BYTES = 2 * 1024**3`, `TileWindowError`, `CacheStats`, `NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)` with `.get_or_load(key, loader)`, `.discard(key)`, `.stats`, `window_native_read(read, bbox) -> NativeRead`, `WHOLE_FILE_RASTER_DRIVERS`, `tile_cache_key(entry) -> str`.

- [ ] **Step 1: Write the failing test for the cache and the windowing**

Create `data/aerial/tests/test_corpus_tile_cache.py`:

```python
"""Byte-bounded, single-flight tile cache and native-window slicing.

    python -m pytest data/aerial/tests/test_corpus_tile_cache.py -v
"""
from __future__ import annotations

import threading

import numpy as np
import pytest

from data.aerial.corpus.tile_cache import (
    DEFAULT_CACHE_BYTES, WHOLE_FILE_RASTER_DRIVERS, NativeReadCache, TileWindowError,
    window_native_read,
)
from data.aerial.types import NativeRead, Provenance, Radiometry


def _read(n=64, origin=(460_800.0, 101_376.0), gsd=1.0, fill=7):
    pixels = np.full((n, n, 3), fill, np.uint8)
    pixels[:, :, 0] = np.arange(n, dtype=np.uint8)[None, :]
    valid = np.ones((n, n), bool)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B"), colour_space="sRGB",
                     scale=(1.0,) * 3, offset=(0.0,) * 3, codec="deflate")
    prov = Provenance(source_id="si_dof", product_id="dof050", route_id="native",
                      tile_id="D0510", native_window=(0, 0, n, n), level=None,
                      transform=(gsd, 0.0, origin[0], 0.0, -gsd, origin[1]),
                      crs="EPSG:3794", source_file_sha256="b" * 64,
                      licence_ref="lic@2026-07-29", route_rendered=False,
                      delivered_gsd_m=gsd)
    return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)


def _nbytes(read):
    return read.pixels.nbytes + read.valid.nbytes


# ── constants ─────────────────────────────────────────────────────────────────
def test_the_byte_bound_is_two_gibibytes():
    assert DEFAULT_CACHE_BYTES == 2 * 1024 ** 3


def test_range_read_drivers_are_not_whole_file():
    assert "cog" not in WHOLE_FILE_RASTER_DRIVERS
    assert "wms_getmap" not in WHOLE_FILE_RASTER_DRIVERS
    assert "wmts_tile" not in WHOLE_FILE_RASTER_DRIVERS
    assert "geotiff" in WHOLE_FILE_RASTER_DRIVERS


# ── windowing ─────────────────────────────────────────────────────────────────
def test_window_slices_the_requested_ground():
    whole = _read(n=64)
    # rows 8..24 from the top, columns 16..48
    bbox = (460_800.0 + 16.0, 101_376.0 - 24.0, 460_800.0 + 48.0, 101_376.0 - 8.0)
    cut = window_native_read(whole, bbox)
    assert cut.pixels.shape == (16, 32, 3)
    assert np.array_equal(cut.pixels, whole.pixels[8:24, 16:48, :])
    assert np.array_equal(cut.valid, whole.valid[8:24, 16:48])


def test_window_rewrites_the_transform_and_the_native_window():
    whole = _read(n=64)
    bbox = (460_800.0 + 16.0, 101_376.0 - 24.0, 460_800.0 + 48.0, 101_376.0 - 8.0)
    cut = window_native_read(whole, bbox)
    assert cut.provenance.transform == (1.0, 0.0, 460_816.0, 0.0, -1.0, 101_368.0)
    assert cut.provenance.native_window == (16, 8, 32, 16)
    assert cut.provenance.source_file_sha256 == "b" * 64   # still the same file


def test_window_keeps_the_radiometry_of_the_whole_read():
    whole = _read()
    cut = window_native_read(whole, (460_800.0, 101_312.0, 460_832.0, 101_376.0))
    assert cut.radiometry == whole.radiometry


def test_window_refuses_a_rotated_transform():
    whole = _read()
    rotated = whole.provenance.__class__(
        **{**whole.provenance.__dict__, "transform": (1.0, 0.3, 0.0, 0.2, -1.0, 0.0)})
    read = NativeRead(pixels=whole.pixels, valid=whole.valid,
                      radiometry=whole.radiometry, provenance=rotated)
    with pytest.raises(TileWindowError, match="rotated"):
        window_native_read(read, (0.0, 0.0, 8.0, 8.0))


def test_window_refuses_ground_outside_the_read():
    whole = _read(n=64)
    with pytest.raises(TileWindowError, match="outside"):
        window_native_read(whole, (500_000.0, 0.0, 500_064.0, 64.0))


# ── cache ─────────────────────────────────────────────────────────────────────
def test_a_second_get_is_a_hit_and_does_not_call_the_loader():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    calls = []

    def loader():
        calls.append(1)
        return _read()

    a = cache.get_or_load("k", loader)
    b = cache.get_or_load("k", loader)
    assert a is b
    assert len(calls) == 1
    assert cache.stats.hits == 1 and cache.stats.misses == 1


def test_eviction_is_by_bytes_and_actually_evicts():
    one = _nbytes(_read(n=64))
    cache = NativeReadCache(max_bytes=2 * one + 1)
    for key in ("a", "b", "c"):
        cache.get_or_load(key, lambda: _read(n=64))
    assert cache.stats.evictions >= 1
    assert cache.stats.bytes_held <= 2 * one + 1

    calls = []

    def loader():
        calls.append(1)
        return _read(n=64)

    cache.get_or_load("a", loader)          # 'a' was the least recent -> evicted
    assert calls == [1]


def test_a_hit_refreshes_recency():
    one = _nbytes(_read(n=64))
    cache = NativeReadCache(max_bytes=2 * one + 1)
    cache.get_or_load("a", lambda: _read(n=64))
    cache.get_or_load("b", lambda: _read(n=64))
    cache.get_or_load("a", lambda: _read(n=64))   # 'a' becomes most recent
    cache.get_or_load("c", lambda: _read(n=64))   # evicts 'b', not 'a'
    calls = []
    cache.get_or_load("a", lambda: calls.append(1) or _read(n=64))
    assert calls == []


def test_an_object_larger_than_the_bound_is_returned_but_not_stored():
    cache = NativeReadCache(max_bytes=1024)
    got = cache.get_or_load("big", lambda: _read(n=64))
    assert got.pixels.shape == (64, 64, 3)
    assert cache.stats.bytes_held == 0
    assert cache.stats.oversized == 1


def test_discard_frees_the_entry():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    cache.get_or_load("k", lambda: _read())
    assert cache.stats.bytes_held > 0
    cache.discard("k")
    assert cache.stats.bytes_held == 0


def test_single_flight_loads_a_key_once_under_concurrency():
    """Two workers hitting one cold key must not both download the sheet."""
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_loader():
        calls.append(1)
        started.set()
        assert release.wait(timeout=5.0)
        return _read()

    results = {}

    def worker(name):
        results[name] = cache.get_or_load("k", slow_loader)

    t1 = threading.Thread(target=worker, args=("a",))
    t1.start()
    assert started.wait(timeout=5.0)
    t2 = threading.Thread(target=worker, args=("b",))
    t2.start()
    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(calls) == 1
    assert results["a"] is results["b"]


def test_a_failing_loader_does_not_wedge_the_key():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    with pytest.raises(OSError):
        cache.get_or_load("k", lambda: (_ for _ in ()).throw(OSError("boom")))
    got = cache.get_or_load("k", lambda: _read())
    assert got.pixels.shape[0] == 64
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_tile_cache.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.tile_cache'`

- [ ] **Step 3: Write `tile_cache.py`**

Create `data/aerial/corpus/tile_cache.py`:

```python
"""Whole-file source-tile reuse (Wave A driver `GeoTiffFileRaster`, concern 3).

`GeoTiffFileRaster` downloads the ENTIRE source sheet on every `read_native`,
whatever window it is asked for. SI DOF sheets are 113 MB and cover 6.75 km2 -
about six 1.024 km crops. Fetching per crop would move ~1 TB to obtain ~19 GB
of real data for the si_neighbours block.

Two mechanisms fix that, and they are deliberately separate:

  * `fetch.fetch_pool` GROUPS work by tile, so one sheet is read once and all
    its crops are cut from that read. Since `lattice.crop_cells_within` only
    emits cells fully inside a tile, each crop belongs to exactly one tile -
    so grouping makes one-fetch-per-tile a guarantee, not a cache-timing
    gamble.
  * `NativeReadCache` covers what grouping cannot: a resumed run, a second
    product or route over the same sheet, and direct `fetch_crop` callers.

The cache is bounded in BYTES, not entries: one decoded DOF sheet is ~108 MB
(27.0 Mpx uint8 RGB + a bool valid mask) while a WMS tile is a few hundred KB,
so an entry count would bound nothing. It measures DECODED bytes, because
decoded arrays are what occupy RAM.

Nothing here is known to any driver. Dispatch is on `raster.name`, which the
`RasterDriver` protocol already requires, so range-read drivers keep fetching
only their window.
"""
from __future__ import annotations

import dataclasses
import threading
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from data.aerial.types import NativeRead

# 2 GiB. One decoded SI DOF sheet is ~108 MB; DEFAULT_WORKERS = 8 means at
# most ~0.85 GiB is being cut from at once, so this leaves room for roughly
# ten further resident sheets without a worker's next tile evicting a sheet
# another worker is still using - and stays well inside an 8 GB node.
DEFAULT_CACHE_BYTES = 2 * 1024 ** 3

# Drivers that download the whole file however small a window is requested.
# The complement (cog, wms_getmap, wmts_tile) issues range or bbox requests
# and must NOT be routed through a whole-sheet read.
WHOLE_FILE_RASTER_DRIVERS = frozenset({"geotiff", "jpeg2000", "ecw", "mrf"})


class TileWindowError(ValueError):
    pass


@dataclass(frozen=True)
class CacheStats:
    hits: int
    misses: int
    evictions: int
    oversized: int
    bytes_held: int


def tile_cache_key(entry) -> str:
    """Identity of one source tile as delivered by one route.

    Route id is part of the key because two routes can serve the same tile at
    different resolutions or with different rendering; source and product ids
    are included because tile id spaces are only unique within a product.
    """
    return f"{entry.source_id}/{entry.product_id}/{entry.route_id}/{entry.tile_id}"


def _read_nbytes(read: NativeRead) -> int:
    return int(read.pixels.nbytes + read.valid.nbytes)


def window_native_read(read: NativeRead,
                       bbox: tuple[float, float, float, float]) -> NativeRead:
    """Cut the ground covered by `bbox` out of an already-decoded whole-tile
    read, rewriting the transform and the native pixel window so the re-fetch
    record still describes exactly these pixels."""
    a, b, c, d, e, f = read.provenance.transform
    if b != 0.0 or d != 0.0:
        raise TileWindowError(
            f"transform {read.provenance.transform} is rotated or sheared; "
            f"windowing a rotated read would silently mis-place the crop")
    if a <= 0.0 or e >= 0.0:
        raise TileWindowError(
            f"transform {read.provenance.transform} is not north-up east-right")

    xmin, ymin, xmax, ymax = bbox
    col0 = int(round((xmin - c) / a))
    col1 = int(round((xmax - c) / a))
    row0 = int(round((ymax - f) / e))
    row1 = int(round((ymin - f) / e))

    h, w = read.pixels.shape[:2]
    if col0 < 0 or row0 < 0 or col1 > w or row1 > h or col1 <= col0 or row1 <= row0:
        raise TileWindowError(
            f"bbox {bbox} maps to pixel window ({col0}, {row0}, {col1}, {row1}) "
            f"which is empty or outside the {w}x{h} read")

    prov = dataclasses.replace(
        read.provenance,
        native_window=(col0, row0, col1 - col0, row1 - row0),
        transform=(a, b, c + a * col0, d, e, f + e * row0))
    return NativeRead(
        pixels=np.ascontiguousarray(read.pixels[row0:row1, col0:col1, :]),
        valid=np.ascontiguousarray(read.valid[row0:row1, col0:col1]),
        radiometry=read.radiometry, provenance=prov)


class NativeReadCache:
    """Byte-bounded LRU of whole-tile reads, with single-flight per key.

    Single-flight matters because the objects are 100 MB-scale downloads: two
    workers arriving at one cold key must not both fetch it. The follower
    waits on the leader's event rather than holding the cache lock, so an
    in-flight 113 MB download never blocks hits on other keys.
    """

    def __init__(self, max_bytes: int = DEFAULT_CACHE_BYTES) -> None:
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, NativeRead]" = OrderedDict()
        self._sizes: dict[str, int] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._bytes = 0
        self._hits = self._misses = self._evictions = self._oversized = 0

    @property
    def stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(hits=self._hits, misses=self._misses,
                              evictions=self._evictions, oversized=self._oversized,
                              bytes_held=self._bytes)

    def discard(self, key: str) -> None:
        with self._lock:
            self._drop(key)

    def _drop(self, key: str) -> None:
        if key in self._entries:
            del self._entries[key]
            self._bytes -= self._sizes.pop(key, 0)

    def _store(self, key: str, value: NativeRead) -> None:
        size = _read_nbytes(value)
        if size > self.max_bytes:
            self._oversized += 1
            return
        self._drop(key)
        while self._bytes + size > self.max_bytes and self._entries:
            oldest, _ = self._entries.popitem(last=False)
            self._bytes -= self._sizes.pop(oldest, 0)
            self._evictions += 1
        self._entries[key] = value
        self._sizes[key] = size
        self._bytes += size

    def get_or_load(self, key: str, loader) -> NativeRead:
        while True:
            with self._lock:
                if key in self._entries:
                    self._entries.move_to_end(key)
                    self._hits += 1
                    return self._entries[key]
                waiter = self._inflight.get(key)
                if waiter is None:
                    event = threading.Event()
                    self._inflight[key] = event
                    break
            # Someone else is already fetching this sheet. Wait outside the
            # lock, then retry: the value may be cached, or the leader may
            # have failed and left the key free for us to take.
            waiter.wait()
            with self._lock:
                if key in self._entries:
                    self._entries.move_to_end(key)
                    self._hits += 1
                    return self._entries[key]
                if key in self._inflight:
                    continue
            # The leader failed; fall through and try to become the leader.

        try:
            value = loader()
        except BaseException:
            with self._lock:
                self._inflight.pop(key, None)
            event.set()
            raise
        with self._lock:
            self._misses += 1
            self._store(key, value)
            self._inflight.pop(key, None)
        event.set()
        return value
```

- [ ] **Step 4: Run the cache tests**

Run: `python -m pytest data/aerial/tests/test_corpus_tile_cache.py -q`
Expected: PASS, 13 passed.

Note on `test_a_second_get_is_a_hit_and_does_not_call_the_loader` asserting `a is b`: the cache returns the stored object, not a copy. That is intentional — copying a 108 MB array per crop would defeat the point — and safe because `NativeRead` is frozen and `window_native_read` slices into new arrays via `ascontiguousarray`.

- [ ] **Step 5: Write the failing test for tile-grouped fetching**

Append to `data/aerial/tests/test_corpus_fetch.py`:

```python
# ── whole-file tiles are read once per tile, not once per crop ────────────────
from data.aerial.corpus.tile_cache import NativeReadCache  # noqa: E402


class _CountingWholeFileRaster:
    """Stands in for GeoTiffFileRaster: ignores the requested window and
    returns the WHOLE tile every time, counting each download."""
    name = "geotiff"

    def __init__(self):
        self.reads = 0

    def read_native(self, req, *, transport):
        self.reads += 1
        whole = dataclasses.replace(req, bbox_native=req.tile.bbox)
        return CogRaster().read_native(whole, transport=transport)


class _CountingCog(CogRaster):
    name = "cog"

    def __init__(self):
        super().__init__()
        self.reads = 0

    def read_native(self, req, *, transport):
        self.reads += 1
        return super().read_native(req, transport=transport)


def _four_crops_over_one_tile(tif_href):
    """Four crop cells inside one 4096x1024 m tile."""
    tile_bbox = (BBOX[0], BBOX[1], BBOX[0] + 4 * 1024.0, BBOX[3])
    base = _entry(tif_href)
    tile = dataclasses.replace(base.tile, bbox=tile_bbox)
    out = []
    for i in range(4):
        bbox = (BBOX[0] + i * 1024.0, BBOX[1], BBOX[0] + (i + 1) * 1024.0, BBOX[3])
        out.append(dataclasses.replace(
            base, crop_id=f"dof050__epsg3794__{450 + i}_98", bbox=bbox, tile=tile))
    return out


def _wide_tif(path):
    """One 4096 x 1024 m sheet at 0.5 m: 8192 x 2048 native pixels."""
    a = np.zeros((2048, 8192, 3), np.uint8)
    a[0::2, 0::2, :] = 100
    a[1::2, 1::2, :] = 100
    return _write_tif(path, a, gsd=0.5)


def test_four_crops_over_one_whole_file_tile_cause_exactly_one_fetch(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    assert raster.reads == 1


def test_a_range_read_route_is_not_routed_through_the_whole_file_cache(tmp_path):
    """cog already fetches only the window; forcing a whole-sheet read on it
    would make transfer worse, not better."""
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingCog()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=4)
    assert report.written == 4, report.rejections
    assert raster.reads == 4


def test_fetch_pool_reports_cache_statistics(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    report = fetch_pool(_four_crops_over_one_tile(href),
                        driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=2)
    assert report.cache_stats.misses == 1
    assert report.cache_stats.hits == 3
    assert report.cache_stats.bytes_held == 0      # discarded after the group


def test_a_shared_cache_survives_between_calls(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    cache = NativeReadCache()
    entries = _four_crops_over_one_tile(href)
    fetch_pool(entries[:2], driver_for=lambda e: (raster, _LocalTransport()),
               out_root=tmp_path / "corpus", workers=1, tile_cache=cache,
               discard_after_group=False)
    fetch_pool(entries[2:], driver_for=lambda e: (raster, _LocalTransport()),
               out_root=tmp_path / "corpus", workers=1, tile_cache=cache,
               discard_after_group=False)
    assert raster.reads == 1


def test_a_crop_outside_its_tile_is_rejected_with_a_reason(tmp_path):
    href = _wide_tif(tmp_path / "sheet.tif")
    raster = _CountingWholeFileRaster()
    stray = dataclasses.replace(
        _four_crops_over_one_tile(href)[0],
        crop_id="dof050__epsg3794__900_98",
        bbox=(921_600.0, 100_352.0, 922_624.0, 101_376.0))
    report = fetch_pool([stray], driver_for=lambda e: (raster, _LocalTransport()),
                        out_root=tmp_path / "corpus", workers=1)
    assert report.rejected == 1
    assert report.rejections["tile_window_error"] == 1
```

- [ ] **Step 6: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_fetch.py -q`
Expected: FAIL — `TypeError: fetch_pool() got an unexpected keyword argument 'tile_cache'`

- [ ] **Step 7: Wire the cache into `fetch.py`**

In `data/aerial/corpus/fetch.py`, add to the imports:

```python
from data.aerial.corpus.tile_cache import (
    DEFAULT_CACHE_BYTES, WHOLE_FILE_RASTER_DRIVERS, CacheStats, NativeReadCache,
    TileWindowError, tile_cache_key, window_native_read,
)
```

Add `"tile_window_error"` to `FETCH_REJECT_REASONS`, after `"coarser_than_target"`:

```python
FETCH_REJECT_REASONS = (
    "read_failed",                  # the driver raised; the crop is skipped, not lost
    "unsupported_bit_depth",        # rescaling would be §5 harmonisation
    "band_identity_unresolved",     # split_footprint refused to guess
    "coarser_than_target",          # would require upsampling (parent §4)
    "tile_window_error",            # the crop is not inside the tile it was paired with
    "valid_fraction_below_minimum",  # design §5 invariant 3
    "missing_rgb_bands",
    "wrong_crop_size",
)
```

Add the read helper immediately above `fetch_crop`:

```python
def _read_crop(entry: PoolEntry, raster, transport, tile_cache) -> "NativeRead":
    """The crop's native pixels, however the route delivers them.

    A range-read driver is asked for the crop window directly. A whole-file
    driver downloads the entire sheet whatever window it is given, so it is
    asked ONCE for the whole tile and the crop is cut out of that read - the
    difference between ~19 GB and ~1 TB for the si_neighbours block.
    """
    if getattr(raster, "name", "") not in WHOLE_FILE_RASTER_DRIVERS:
        return raster.read_native(
            NativeRequest(tile=entry.tile, bbox_native=entry.bbox,
                          delivered_gsd_m=entry.delivered_gsd_m, level=None),
            transport=transport)

    def load():
        return raster.read_native(
            NativeRequest(tile=entry.tile, bbox_native=entry.tile.bbox,
                          delivered_gsd_m=entry.delivered_gsd_m, level=None),
            transport=transport)

    whole = (tile_cache.get_or_load(tile_cache_key(entry), load)
             if tile_cache is not None else load())
    return window_native_read(whole, entry.bbox)
```

Change `fetch_crop`'s signature and its read block:

```python
def fetch_crop(entry: PoolEntry, *, raster, transport, out_root: Path,
               tile_cache: NativeReadCache | None = None) -> FetchOutcome:
```

```python
    try:
        read = _read_crop(entry, raster, transport, tile_cache)
    except TileWindowError as exc:
        return _reject(entry, reject_path, "tile_window_error", str(exc))
    except Exception as exc:            # noqa: BLE001 - one bad tile must not
        # abort a 85,000-crop run; the reason is persisted and the crop can be
        # retried by deleting its reject sidecar.
        return _reject(entry, reject_path, "read_failed", repr(exc))
```

(The `req = NativeRequest(...)` line that preceded the old `try` is deleted — `_read_crop` builds the request now.)

Add `cache_stats` to `FetchReport`:

```python
@dataclass(frozen=True)
class FetchReport:
    outcomes: tuple[FetchOutcome, ...]
    records: tuple[IngestRecord, ...]
    written: int
    skipped: int
    rejected: int
    rejections: dict          # reason -> count, for the QC report (§5 invariant 5)
    cache_stats: CacheStats
```

Replace `fetch_pool` entirely:

```python
def fetch_pool(entries: Sequence[PoolEntry], *, driver_for, out_root: Path,
               workers: int = DEFAULT_WORKERS,
               tile_cache: NativeReadCache | None = None,
               max_cache_bytes: int = DEFAULT_CACHE_BYTES,
               discard_after_group: bool = True) -> FetchReport:
    """Ingest every entry, resumably and in parallel, ONE SOURCE TILE AT A TIME.

    Work is grouped by tile and dispatched per group, not per crop. Every crop
    from a tile is cut from a single read, which is what makes one-fetch-per-
    tile a guarantee rather than a cache-timing gamble: `crop_cells_within`
    only emits cells fully inside a tile, so a crop belongs to exactly one
    tile and no group can steal another's work.

    `discard_after_group` drops a tile as soon as its group is finished, so
    peak memory is bounded by `workers x tile size` (~0.85 GiB at 8 workers on
    SI DOF) rather than by the cache bound. Pass False to keep a cache warm
    across calls - a resumed run, or two products over one sheet.

    Resumability is carried entirely by the per-crop sidecars, so this needs
    no shared mutable state beyond the cache and an interrupted run is
    restarted by calling it again with the same entries.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    if tile_cache is None:
        tile_cache = NativeReadCache(max_bytes=max_cache_bytes)

    groups: dict[str, list[PoolEntry]] = {}
    for entry in entries:
        groups.setdefault(tile_cache_key(entry), []).append(entry)
    ordered = [(key, sorted(groups[key], key=lambda e: e.crop_id))
               for key in sorted(groups)]

    def one_group(item) -> list[FetchOutcome]:
        key, group = item
        # One driver pair per tile, not per crop: a rasterio handle and an
        # HTTP session are not safe to share across threads, but a group runs
        # entirely in one thread.
        raster, transport = driver_for(group[0])
        try:
            return [fetch_crop(entry, raster=raster, transport=transport,
                               out_root=out_root, tile_cache=tile_cache)
                    for entry in group]
        finally:
            if discard_after_group:
                tile_cache.discard(key)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        outcomes = [o for chunk in pool.map(one_group, ordered) for o in chunk]

    outcomes.sort(key=lambda o: o.crop_id)
    rejections = Counter(o.reason for o in outcomes if o.status == "rejected")
    return FetchReport(
        outcomes=tuple(outcomes),
        records=tuple(o.record for o in outcomes if o.record is not None),
        written=sum(1 for o in outcomes if o.status == "written"),
        skipped=sum(1 for o in outcomes if o.status == "skipped"),
        rejected=sum(1 for o in outcomes if o.status == "rejected"),
        rejections=dict(rejections),
        cache_stats=tile_cache.stats)
```

- [ ] **Step 8: Publish the cache statistics in the ingest report**

In `data/aerial/corpus/ingest.py`, inside `write_ingest_report`'s `payload`, add after `"fetch_rejections"`:

```python
        "cache_stats": {
            "hits": result.fetch.cache_stats.hits,
            "misses": result.fetch.cache_stats.misses,
            "evictions": result.fetch.cache_stats.evictions,
            "oversized": result.fetch.cache_stats.oversized,
        },
```

and extend the ingest report test in `data/aerial/tests/test_corpus_ingest.py`:

```python
def test_the_report_publishes_tile_cache_statistics(tmp_path):
    payload = json.loads(_run(tmp_path).report_path.read_text())
    assert set(payload["cache_stats"]) == {"hits", "misses", "evictions", "oversized"}
```

- [ ] **Step 9: Run the affected suites**

Run: `python -m pytest data/aerial/tests/test_corpus_tile_cache.py data/aerial/tests/test_corpus_fetch.py data/aerial/tests/test_corpus_ingest.py -q`
Expected: PASS — 13 + 29 + 8.

- [ ] **Step 10: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 19 (13 cache + 5 fetch + 1 ingest).

- [ ] **Step 11: Commit**

```bash
git add data/aerial/corpus/tile_cache.py data/aerial/corpus/fetch.py \
        data/aerial/corpus/ingest.py data/aerial/tests/test_corpus_tile_cache.py \
        data/aerial/tests/test_corpus_fetch.py data/aerial/tests/test_corpus_ingest.py
git commit -m "corpus: group fetch work by source tile and cache whole-file reads (2 GiB LRU, single-flight)"
```

---

### Task 14: Source, licence and register the admin boundary layer

Task 3 makes `admin_region` a sub-national unit derived from the crop centroid where the source carries no region field. **Six of the nine Wave A sources have no such field**, so without a boundary layer they pool zero crops. That makes the layer a pilot blocker, not a caller-supplied nicety, and it carries its own licence that must enter the licence manifest.

**What was verified live on 2026-07-30, not recalled:**

| Layer | Verdict | Evidence |
|---|---|---|
| **Natural Earth 1:10m Admin 1 – States/Provinces** | **USE.** Public domain, commercial use explicit: *"renounce all financial claim to the maps and invites you to use them for personal, educational, and commercial purposes."* Attribution not required. v5.1.1, 4,596 features, EPSG:4326, zip sha256 `efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05` | `https://www.naturalearthdata.com/about/terms-of-use/` (HTTP 200) |
| **Eurostat GISCO NUTS** | **REJECTED — non-commercial.** The download terms state verbatim: *"the data will not be used for commercial purposes"*, and *"If you intend to use the data commercially, please contact EuroGeographics"*. Same disqualification as GADM. Europe-only anyway. | `https://ec.europa.eu/eurostat/web/gisco/geodata/statistical-units` (HTTP 200) |
| **GADM** | **REJECTED — explicitly non-commercial** (coordinator's standing instruction; not re-probed). | — |
| **BKG VG250 (Verwaltungsgebiete 1:250 000), Kreise layer** | **USE for Germany only.** *"Die Daten werden geldleistungsfrei gemäß der Datenlizenz Deutschland Namensnennung 2.0 zur Verfügung gestellt."*, and dl-de/by-2-0 permits *"die kommerzielle und nicht kommerzielle Nutzung"* including modification, derived datasets and transfer to third parties. Attribution required. | `https://gdz.bkg.bund.de/.../verwaltungsgebiete-1-250-000-stand-01-01-vg250-01-01.html` and `https://www.govdata.de/dl-de/by-2-0` (both HTTP 200) |

**Which countries Natural Earth resolves, measured against the real shapefile** (`geopandas.read_file`, point-in-polygon at one real centroid per country):

| Country | Required unit | NE attribute | Verified value | Verdict |
|---|---|---|---|---|
| US | state | `name` | Minnesota @ (-93.20, 44.90) | ✅ 51 features |
| CH | canton | `name` | Zürich @ (8.54, 47.37) | ✅ 26 features |
| AT | Bundesland | `name` | Tirol @ (11.40, 47.27) | ✅ 9 features |
| IT | provincia | `name` | Udine @ (13.24, 45.97) | ✅ 110 features; FVG = Gorizia, Pordenone, Trieste, Udine |
| ES | provincia | `name` | Madrid @ (-3.70, 40.42) | ✅ 50 provinces + 2 autonomous cities (NE's `type_en` mislabels them "Autonomous Community"; the geometries and names are the provinces) |
| NL | provincie | `name` | Utrecht @ (5.12, 52.09) | ✅ 12 provinces + 3 special municipalities |
| NZ | region | `name` | Auckland @ (174.77, -36.85) | ✅ 23 regional/unitary authorities |
| SI | statistical region | **`region`** | Osrednjeslovenska @ (14.51, 46.06) | ✅ exactly the 12 NUTS-3 regions, 0 nulls, polygons partition (one hit per point). **`name` would return a municipality and is the wrong property.** |
| DE | **Landkreis** | `name` → Bundesland; `region` is null | Niedersachsen @ (9.73, 52.37) | ❌ **TOO COARSE — 16 features. Niedersachsen is one unit, which is exactly the cap failure this field exists to prevent.** |

**So Germany, and only Germany, needs a second layer.** With NE alone, `de_niedersachsen` would be one administrative region capped at 20% of `eu_rest`'s 15,000 = 3,000 crops, against the 5,712 capacity design §7.3 assigns it — a silent 2,712-crop shortfall. BKG VG250's `VG250_KRS` layer gives the ~400 Kreise/Landkreise, so Niedersachsen splits into ~45 units and the cap constrains spread instead of supply.

Note for reviewers: parent §3 excludes *"DE BKG DOP20 nationwide (ZSGT/AdV fee schedules — not open data)"*. That is BKG's **imagery** product. VG250 is a different product, published `geldleistungsfrei` under dl-de/by-2-0; the exclusion does not reach it, and this task records the evidence for that separately rather than relying on the reader to notice.

**Files:**
- Create: `scripts/fetch_admin_boundaries.py`
- Create: `data/aerial/corpus/boundaries.py`
- Create: `data/aerial/sources/licences/natural_earth_pd@2026-07-30.{txt,json}`, `data/aerial/sources/licences/de_bkg_dlde_by20@2026-07-30.{txt,json}` (written by the script)
- Create: `data/aerial/sources/evidence/ev_ne_pd_01.json`, `ev_ne_commercial_01.json`, `ev_bkg_vg250_free_01.json`, `ev_dlde_by20_commercial_01.json`
- Modify: `data/aerial/sources/schema.py` (`StratificationSource.gsd_m` becomes optional)
- Modify: `data/aerial/sources/registry.yaml` (two licences, two `stratification_sources`)
- Test: `data/aerial/tests/test_corpus_boundaries.py`

**Interfaces:**
- Consumes: `attribution.REQUIRED_GRANULARITY`, `AdminRegionResolver`; `sources.loader.load_registry`; `sources.stores.LicenceStore`, `EvidenceStore`.
- Produces: `BOUNDARIES_ROOT`, `NE_LAYER_FILENAME = "admin_ne10m.geojson"`, `DE_KREISE_LAYER_FILENAME = "admin_de_kreise.geojson"`, `LOCKFILE_NAME = "SOURCES.lock.json"`, `MissingBoundaryLayerError`, `WaveARegions(ne_features, de_features)`, `load_wave_a_boundaries(root=BOUNDARIES_ROOT) -> WaveARegions`, `NE_UNIT_PROPERTY_BY_COUNTRY`.

- [ ] **Step 1: Make `gsd_m` optional for a vector stratification layer**

A boundary polygon layer has no ground sampling distance. Inventing one would be exactly the fabrication design §9 forbids, so the field becomes optional rather than filled with a plausible number. This is additive: `esa_worldcover`'s existing `gsd_m: 10.0` still validates.

In `data/aerial/sources/schema.py`, change `StratificationSource`:

```python
class StratificationSource(_Strict):
    id: str
    name: str
    # None for a vector layer. A boundary polygon set has no ground sampling
    # distance, and a plausible-looking number would be fabricated metadata.
    gsd_m: float | None = None
    licence: str
    endpoint: str
    versions: list[str]
    attribution_string: str
```

- [ ] **Step 2: Write the failing tests**

Create `data/aerial/tests/test_corpus_boundaries.py`:

```python
"""The admin boundary layer: licence hygiene, dispatch logic, real units.

The two normalised GeoJSON layers are DERIVED data and are not committed;
`scripts/fetch_admin_boundaries.py` reproduces them. Tests that need them skip
when they are absent. Everything else - the dispatch logic, the registry
entries, the archived licences and the evidence quotes - runs offline and
always.

    python -m pytest data/aerial/tests/test_corpus_boundaries.py -v
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from data.aerial.corpus.attribution import REQUIRED_GRANULARITY, admin_region_for
from data.aerial.corpus.boundaries import (
    BOUNDARIES_ROOT, DE_KREISE_LAYER_FILENAME, NE_LAYER_FILENAME,
    NE_UNIT_PROPERTY_BY_COUNTRY, MissingBoundaryLayerError, WaveARegions,
    load_wave_a_boundaries,
)
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry
from data.aerial.sources.stores import EvidenceStore, LicenceStore
from data.aerial.types import SourceTile

LICENCE_ROOT = Path("data/aerial/sources/licences")
EVIDENCE_ROOT = Path("data/aerial/sources/evidence")

# One real centroid per Wave A country, and the unit that must come back.
# Values measured against ne_10m_admin_1_states_provinces v5.1.1 on 2026-07-30.
REAL_CENTROIDS = {
    "US": ((-93.20, 44.90), "Minnesota"),
    "CH": ((8.54, 47.37), "Zürich"),
    "AT": ((11.40, 47.27), "Tirol"),
    "IT": ((13.24, 45.97), "Udine"),
    "ES": ((-3.70, 40.42), "Madrid"),
    "NL": ((5.12, 52.09), "Utrecht"),
    "NZ": ((174.77, -36.85), "Auckland"),
    "SI": ((14.51, 46.06), "Osrednjeslovenska"),
}
DE_CENTROID = (9.73, 52.37)          # Hannover; must NOT come back as "Niedersachsen"


def _tile(source_id="si_dof", product_id="dof050"):
    return SourceTile(source_id=source_id, product_id=product_id, tile_id="t",
                      bbox=(0.0, 0.0, 1024.0, 1024.0), tile_crs="EPSG:3794",
                      native_gsd_m=0.5, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href="https://example.invalid/x")


def _layers_present():
    return ((BOUNDARIES_ROOT / NE_LAYER_FILENAME).exists()
            and (BOUNDARIES_ROOT / DE_KREISE_LAYER_FILENAME).exists())


needs_layers = pytest.mark.skipif(
    not _layers_present(),
    reason="run `python scripts/fetch_admin_boundaries.py` to build the layers")


# ── the property table, which is where SI and DE differ ───────────────────────
def test_slovenia_reads_the_region_attribute_not_the_name():
    """Natural Earth's SI `name` is a municipality; only `region` carries the
    12 NUTS-3 statistical regions."""
    assert NE_UNIT_PROPERTY_BY_COUNTRY["SI"] == "region"
    assert NE_UNIT_PROPERTY_BY_COUNTRY["US"] == "name"


def test_germany_is_not_served_by_natural_earth():
    """NE admin-1 gives DE the 16 Bundesländer; Niedersachsen would be one
    administrative region and the 20% cap would bind at 3,000 of eu_rest's
    15,000. Germany must come from the Kreise layer."""
    assert "DE" not in NE_UNIT_PROPERTY_BY_COUNTRY


def test_every_wave_a_country_is_covered_by_one_layer_or_the_other():
    countries = {"US", "SI", "CH", "AT", "IT", "ES", "NL", "NZ", "DE"}
    assert countries - set(NE_UNIT_PROPERTY_BY_COUNTRY) == {"DE"}


# ── dispatch logic, offline ───────────────────────────────────────────────────
def _synthetic():
    """Two NE-shaped features (one DE, one SI) and one DE Kreis inside the DE
    polygon, so the dispatch can be exercised without the real layers."""
    ne = {"type": "FeatureCollection", "features": [
        {"type": "Feature",
         "properties": {"unit": "Niedersachsen", "iso_a2": "DE"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[9.0, 52.0], [10.0, 52.0], [10.0, 53.0], [9.0, 53.0], [9.0, 52.0]]]}},
        {"type": "Feature",
         "properties": {"unit": "Osrednjeslovenska", "iso_a2": "SI"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[14.0, 45.8], [15.0, 45.8], [15.0, 46.5], [14.0, 46.5], [14.0, 45.8]]]}},
    ]}
    de = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"unit": "03241-Region Hannover"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[9.4, 52.2], [9.9, 52.2], [9.9, 52.6], [9.4, 52.6], [9.4, 52.2]]]}},
    ]}
    return WaveARegions(ne, de)


def test_a_non_german_point_returns_the_natural_earth_unit():
    assert _synthetic().region_for(_tile(), (14.5, 46.0)) == "Osrednjeslovenska"


def test_a_german_point_returns_the_kreis_not_the_bundesland():
    got = _synthetic().region_for(_tile(), (9.73, 52.37))
    assert got == "03241-Region Hannover"
    assert got != "Niedersachsen"


def test_a_german_point_outside_the_kreise_layer_returns_none():
    """Not a silent downgrade to the Bundesland: the caller counts a refusal."""
    assert _synthetic().region_for(_tile(), (9.1, 52.9)) is None


def test_a_point_outside_every_polygon_returns_none():
    """Natural Earth 1:10m is land-only, so an offshore crop resolves to
    nothing and becomes a counted refusal in plan_pool."""
    assert _synthetic().region_for(_tile(), (0.0, 0.0)) is None


def test_the_resolver_plugs_into_admin_region_for():
    got = admin_region_for("ch_swisstopo", _tile("ch_swisstopo", "swissimage"),
                           (14.5, 46.0), country="CH", boundaries=_synthetic())
    assert got == "CH-Osrednjeslovenska"     # synthetic polygons; the wiring is the point


def test_a_missing_layer_names_the_command_that_builds_it(tmp_path):
    with pytest.raises(MissingBoundaryLayerError, match="fetch_admin_boundaries"):
        load_wave_a_boundaries(tmp_path)


# ── licence hygiene, offline ──────────────────────────────────────────────────
def test_both_boundary_licences_resolve_and_verify():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    store = LicenceStore(LICENCE_ROOT)
    for lid in ("natural_earth_pd", "de_bkg_dlde_by20"):
        assert lid in registry.licences
        assert store.verify(registry.licences[lid].snapshot_id) is True


def test_natural_earth_is_not_upgraded_to_a_creative_commons_licence():
    lic = load_registry(DEFAULT_REGISTRY_PATH).licences["natural_earth_pd"]
    assert lic.spdx is None
    assert "public domain" in lic.instrument.lower()


def test_both_layers_permit_commercial_use_and_redistribution():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    for lid in ("natural_earth_pd", "de_bkg_dlde_by20"):
        rights = registry.licences[lid].rights
        for use in ("train_research", "train_commercial",
                    "redistribute_pixels_crops", "redistribute_examples"):
            assert rights[use].decision == "allow", (lid, use)


def test_every_boundary_evidence_quote_is_a_substring_of_its_archive():
    store = EvidenceStore(EVIDENCE_ROOT)
    for ev_id in ("ev_ne_pd_01", "ev_ne_commercial_01",
                  "ev_bkg_vg250_free_01", "ev_dlde_by20_commercial_01"):
        record = store.load(ev_id)
        assert record.archived_path, ev_id
        text = Path(record.archived_path).read_text(encoding="utf-8")
        assert record.quote in text, ev_id


def test_both_layers_are_registered_as_stratification_sources():
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    by_id = {s.id: s for s in registry.stratification_sources}
    assert "natural_earth_admin1" in by_id
    assert "de_bkg_vg250_kreise" in by_id
    assert by_id["natural_earth_admin1"].gsd_m is None      # a vector layer has none
    assert by_id["de_bkg_vg250_kreise"].licence == "de_bkg_dlde_by20@2026-07-30"
    assert "dl-de/by-2-0" in by_id["de_bkg_vg250_kreise"].attribution_string


def test_eurostat_nuts_is_recorded_as_excluded_and_why():
    """Verified 2026-07-30: GISCO's own terms say the data will not be used
    for commercial purposes. Recording the rejection stops it being
    reconsidered from memory later."""
    excluded = load_registry(DEFAULT_REGISTRY_PATH).excluded
    assert "eurostat_gisco_nuts" in excluded
    assert "commercial" in excluded["eurostat_gisco_nuts"].lower()


# ── the real layers ───────────────────────────────────────────────────────────
@needs_layers
def test_the_required_unit_resolves_for_one_real_centroid_per_country():
    regions = load_wave_a_boundaries()
    for country, (centroid, expected) in REAL_CENTROIDS.items():
        assert regions.region_for(_tile(), centroid) == expected, country


@needs_layers
def test_germany_resolves_to_a_kreis_and_never_to_the_bundesland():
    got = load_wave_a_boundaries().region_for(_tile(), DE_CENTROID)
    assert got is not None
    assert "Niedersachsen" not in got
    assert REQUIRED_GRANULARITY["de_niedersachsen"] == "landkreis"


@needs_layers
def test_the_lockfile_records_what_was_actually_downloaded():
    lock = json.loads((BOUNDARIES_ROOT / "SOURCES.lock.json").read_text())
    assert lock["natural_earth_admin1"]["sha256"] == (
        "efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05")
    assert lock["de_bkg_vg250_kreise"]["sha256"]
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_corpus_boundaries.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.boundaries'`

- [ ] **Step 4: Write `boundaries.py`**

Create `data/aerial/corpus/boundaries.py`:

```python
"""The admin boundary layers behind `attribution.admin_region_for`.

Six of the nine Wave A sources carry no administrative field of any kind, so
without these layers they pool zero crops (Task 3). Two layers, because one
does not do the job:

  * NATURAL EARTH 1:10m ADMIN 1 (v5.1.1) - public domain, commercial use
    explicit, no attribution required. Verified 2026-07-30. It resolves US
    states, CH cantons, AT Bundeslaender, IT and ES provinces, NL provincies,
    NZ regions, and - through its `region` attribute, NOT `name` - the 12
    Slovenian NUTS-3 statistical regions.
  * BKG VG250 KREISE - for GERMANY ONLY. Natural Earth gives Germany its 16
    Bundeslaender, which would make Niedersachsen a single administrative
    region capped at 20% of eu_rest's 15,000 = 3,000 crops against the 5,712
    capacity design §7.3 assigns it. VG250's ~400 Kreise split it properly.
    `geldleistungsfrei` under dl-de/by-2-0, which permits commercial use,
    modification, derived datasets and redistribution with attribution.

Eurostat GISCO NUTS was checked and REJECTED: its download terms state "the
data will not be used for commercial purposes". GADM is likewise
non-commercial. Neither may be used.

The layers themselves are derived data and are not committed. Build them with

    python scripts/fetch_admin_boundaries.py

which downloads, checksums, normalises to a single `unit` property, archives
both licence texts and writes SOURCES.lock.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from data.aerial.types import SourceTile

BOUNDARIES_ROOT = Path("data/aerial/corpus/boundaries")
NE_LAYER_FILENAME = "admin_ne10m.geojson"
DE_KREISE_LAYER_FILENAME = "admin_de_kreise.geojson"
LOCKFILE_NAME = "SOURCES.lock.json"

# Which Natural Earth attribute carries the unit each country needs. Slovenia
# is the exception that matters: its `name` is a municipality or a city, and
# only `region` holds the 12 NUTS-3 statistical regions. Germany is absent on
# purpose - NE only has its Bundeslaender.
NE_UNIT_PROPERTY_BY_COUNTRY: Mapping[str, str] = {
    "US": "name",     # state
    "CH": "name",     # canton
    "AT": "name",     # Bundesland
    "IT": "name",     # provincia
    "ES": "name",     # provincia
    "NL": "name",     # provincie
    "NZ": "name",     # region
    "SI": "region",   # statistical region (NUTS-3), 12 of them
}


class MissingBoundaryLayerError(FileNotFoundError):
    pass


class _PointIndex:
    """Point-in-polygon over a GeoJSON FeatureCollection, returning the whole
    property dict of the covering feature."""

    def __init__(self, features: Mapping) -> None:
        feats = list(features["features"])
        self._props = [dict(f["properties"]) for f in feats]
        self._geoms = [shape(f["geometry"]) for f in feats]
        self._tree = STRtree(self._geoms) if self._geoms else None

    def lookup(self, lon: float, lat: float) -> dict | None:
        if self._tree is None:
            return None
        pt = Point(lon, lat)
        for idx in self._tree.query(pt):
            if self._geoms[int(idx)].covers(pt):
                return self._props[int(idx)]
        return None


class WaveARegions:
    """`attribution.AdminRegionResolver` over the two layers.

    One lookup in Natural Earth yields both the country and, for eight of the
    nine Wave A countries, the unit itself. Germany falls through to the
    Kreise layer. A miss returns None - never a coarser unit, because a
    coarser unit is precisely the cap failure this whole field exists to
    prevent.
    """

    def __init__(self, ne_features: Mapping, de_features: Mapping) -> None:
        self._ne = _PointIndex(ne_features)
        self._de = _PointIndex(de_features)

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        lon, lat = centroid_lonlat
        hit = self._ne.lookup(lon, lat)
        if hit is None:
            return None
        if hit.get("iso_a2") == "DE":
            kreis = self._de.lookup(lon, lat)
            return kreis["unit"] if kreis else None
        return hit.get("unit") or None


def load_wave_a_boundaries(root: Path = BOUNDARIES_ROOT) -> WaveARegions:
    root = Path(root)
    paths = [root / NE_LAYER_FILENAME, root / DE_KREISE_LAYER_FILENAME]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise MissingBoundaryLayerError(
            f"admin boundary layer(s) not built: {[str(p) for p in missing]}. "
            f"Run `python scripts/fetch_admin_boundaries.py` to download, verify "
            f"and normalise them. Without them, six of the nine Wave A sources "
            f"pool zero crops by design (design §7.2).")
    return WaveARegions(json.loads(paths[0].read_text(encoding="utf-8")),
                        json.loads(paths[1].read_text(encoding="utf-8")))
```

- [ ] **Step 5: Write the fetch/verify script**

Create `scripts/fetch_admin_boundaries.py`:

```python
"""Download, verify and normalise the admin boundary layers (corpus Task 14).

    python scripts/fetch_admin_boundaries.py          # build
    python scripts/fetch_admin_boundaries.py --check   # verify only, exit 1 on drift

Writes, under data/aerial/corpus/boundaries/:

    admin_ne10m.geojson      unit + iso_a2, one feature per admin-1 polygon
    admin_de_kreise.geojson  unit, one feature per German Kreis
    SOURCES.lock.json        url, sha256 and feature count of each download

and, under data/aerial/sources/licences/, the two archived licence texts with
their sha256 sidecars, in the same shape LicenceStore already expects.

The German zip is published at a rolling "aktuell" URL, so its checksum
changes when BKG republishes. The lockfile makes that visible in git rather
than silent; the Natural Earth zip is version-pinned and its sha256 is
asserted.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import certifi
import geopandas as gpd
import requests

from data.aerial.corpus.boundaries import (
    BOUNDARIES_ROOT, DE_KREISE_LAYER_FILENAME, LOCKFILE_NAME, NE_LAYER_FILENAME,
    NE_UNIT_PROPERTY_BY_COUNTRY,
)

LICENCE_ROOT = Path("data/aerial/sources/licences")
EVIDENCE_ROOT = Path("data/aerial/sources/evidence")
RETRIEVED_ON = "2026-07-30"

NE_URL = ("https://naciscdn.org/naturalearth/10m/cultural/"
          "ne_10m_admin_1_states_provinces.zip")
NE_SHA256 = "efc59726337323058f9446210adc96673179cd344e053666ee3d28cb58ba2b05"
NE_TERMS_URL = "https://www.naturalearthdata.com/about/terms-of-use/"

BKG_URL = ("https://daten.gdz.bkg.bund.de/produkte/vg/vg250_ebenen_0101/aktuell/"
           "vg250_01-01.utm32s.shape.ebenen.zip")
BKG_MD5_URL = BKG_URL + ".md5"
BKG_PRODUCT_URL = ("https://gdz.bkg.bund.de/index.php/default/digitale-geodaten/"
                   "verwaltungsgebiete/verwaltungsgebiete-1-250-000-stand-01-01-"
                   "vg250-01-01.html")
DLDE_URL = "https://www.govdata.de/dl-de/by-2-0"


def _get(url: str) -> bytes:
    resp = requests.get(url, timeout=300, verify=certifi.where())
    resp.raise_for_status()
    return resp.content


def page_text(raw: bytes) -> str:
    """Tag-stripped, whitespace-collapsed page text.

    The evidence quotes are literal substrings of THIS output, so the
    normalisation must stay byte-stable - do not 'improve' it.
    """
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", t, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", t).strip()


def archive_licence(snapshot_id: str, url: str, text: str) -> str:
    LICENCE_ROOT.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (LICENCE_ROOT / f"{snapshot_id}.txt").write_text(text, encoding="utf-8")
    (LICENCE_ROOT / f"{snapshot_id}.json").write_text(
        json.dumps({"snapshot_id": snapshot_id, "source_url": url,
                    "retrieved_on": RETRIEVED_ON, "sha256": digest},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


def build_natural_earth(raw: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = [n for n in zf.namelist() if n.endswith(".shp")]
        target = BOUNDARIES_ROOT / "_ne_src"
        target.mkdir(parents=True, exist_ok=True)
        zf.extractall(target)
    gdf = gpd.read_file(target / Path(names[0]).name).to_crs("EPSG:4326")
    keep = gdf[gdf["iso_a2"].isin(NE_UNIT_PROPERTY_BY_COUNTRY)].copy()
    keep["unit"] = [row[NE_UNIT_PROPERTY_BY_COUNTRY[row["iso_a2"]]]
                    for _, row in keep.iterrows()]
    missing = keep["unit"].isna().sum()
    if missing:
        raise SystemExit(f"{missing} Natural Earth features have no unit value; "
                         f"a null unit would silently become an unresolved region")
    out = keep[["unit", "iso_a2", "geometry"]]
    out.to_file(BOUNDARIES_ROOT / NE_LAYER_FILENAME, driver="GeoJSON")
    return len(out)


def build_bkg_kreise(raw: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = [n for n in zf.namelist() if n.upper().endswith("VG250_KRS.SHP")]
        if not names:
            raise SystemExit("VG250_KRS.shp not found in the BKG archive")
        target = BOUNDARIES_ROOT / "_de_src"
        target.mkdir(parents=True, exist_ok=True)
        zf.extractall(target)
    shp = next(p for p in target.rglob("*") if p.name.upper() == "VG250_KRS.SHP")
    gdf = gpd.read_file(shp).to_crs("EPSG:4326")
    # AGS is the 5-digit official key and is unique; GEN alone is not (two
    # "Muenchen" Kreise exist). Both, so the dataset card stays readable.
    gdf["unit"] = gdf["AGS"].astype(str) + "-" + gdf["GEN"].astype(str)
    out = gdf[["unit", "geometry"]]
    out.to_file(BOUNDARIES_ROOT / DE_KREISE_LAYER_FILENAME, driver="GeoJSON")
    return len(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="verify checksums and layer presence only")
    args = parser.parse_args()
    BOUNDARIES_ROOT.mkdir(parents=True, exist_ok=True)
    lock_path = BOUNDARIES_ROOT / LOCKFILE_NAME

    if args.check:
        if not lock_path.exists():
            print("no SOURCES.lock.json; run without --check first", file=sys.stderr)
            return 1
        lock = json.loads(lock_path.read_text())
        ne_raw = _get(NE_URL)
        actual = hashlib.sha256(ne_raw).hexdigest()
        if actual != lock["natural_earth_admin1"]["sha256"]:
            print(f"Natural Earth zip changed: {actual}", file=sys.stderr)
            return 1
        print("boundary sources unchanged")
        return 0

    ne_raw = _get(NE_URL)
    ne_sha = hashlib.sha256(ne_raw).hexdigest()
    if ne_sha != NE_SHA256:
        raise SystemExit(
            f"Natural Earth zip sha256 {ne_sha} != pinned {NE_SHA256}; the "
            f"licence and the per-country unit table were verified against the "
            f"pinned build, so refuse rather than silently use a different one")
    ne_count = build_natural_earth(ne_raw)

    bkg_raw = _get(BKG_URL)
    published_md5 = _get(BKG_MD5_URL).decode().split()[0]
    actual_md5 = hashlib.md5(bkg_raw).hexdigest()
    if actual_md5 != published_md5:
        raise SystemExit(f"BKG zip md5 {actual_md5} != published {published_md5}")
    bkg_sha = hashlib.sha256(bkg_raw).hexdigest()
    de_count = build_bkg_kreise(bkg_raw)

    ne_licence_sha = archive_licence("natural_earth_pd@2026-07-30", NE_TERMS_URL,
                                     page_text(_get(NE_TERMS_URL)))
    bkg_licence_sha = archive_licence("de_bkg_dlde_by20@2026-07-30", DLDE_URL,
                                      page_text(_get(DLDE_URL)))
    (EVIDENCE_ROOT / "ev_bkg_vg250_free_01.txt").write_text(
        page_text(_get(BKG_PRODUCT_URL)), encoding="utf-8")

    lock_path.write_text(json.dumps({
        "natural_earth_admin1": {"url": NE_URL, "sha256": ne_sha,
                                 "features": ne_count, "version": "5.1.1"},
        "de_bkg_vg250_kreise": {"url": BKG_URL, "sha256": bkg_sha,
                                "md5": actual_md5, "features": de_count},
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(f"natural_earth_admin1: {ne_count} features")
    print(f"de_bkg_vg250_kreise:  {de_count} features")
    print("paste into registry.yaml:")
    print(f"  natural_earth_pd.text_sha256:   {ne_licence_sha}")
    print(f"  de_bkg_dlde_by20.text_sha256:   {bkg_licence_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

Add `data/aerial/corpus/boundaries/` to `.gitignore` except the lockfile:

```gitignore
data/aerial/corpus/boundaries/*
!data/aerial/corpus/boundaries/SOURCES.lock.json
```

- [ ] **Step 6: Run the script and write the evidence records**

Run: `python scripts/fetch_admin_boundaries.py`
Expected: prints `natural_earth_admin1: <n> features` (n is the count of features in the eight covered countries), `de_bkg_vg250_kreise: ~400 features`, and the two `text_sha256` values.

Then create the four evidence records. The quotes below are verbatim substrings of the archives the script just wrote — copy them exactly.

`data/aerial/sources/evidence/ev_ne_pd_01.json`:

```json
{
  "evidence_id": "ev_ne_pd_01",
  "url": "https://www.naturalearthdata.com/about/terms-of-use/",
  "quote": "All versions of Natural Earth raster + vector map data found on this website are in the public domain.",
  "retrieved_on": "2026-07-30",
  "sha256": "<the natural_earth_pd text_sha256 the script printed>",
  "archived_path": "data/aerial/sources/licences/natural_earth_pd@2026-07-30.txt"
}
```

`data/aerial/sources/evidence/ev_ne_commercial_01.json`:

```json
{
  "evidence_id": "ev_ne_commercial_01",
  "url": "https://www.naturalearthdata.com/about/terms-of-use/",
  "quote": "renounce all financial claim to the maps and invites you to use them for personal, educational, and commercial purposes.",
  "retrieved_on": "2026-07-30",
  "sha256": "<the natural_earth_pd text_sha256 the script printed>",
  "archived_path": "data/aerial/sources/licences/natural_earth_pd@2026-07-30.txt"
}
```

`data/aerial/sources/evidence/ev_dlde_by20_commercial_01.json`:

```json
{
  "evidence_id": "ev_dlde_by20_commercial_01",
  "url": "https://www.govdata.de/dl-de/by-2-0",
  "quote": "Die bereitgestellten Daten und Metadaten dürfen für die kommerzielle und nicht kommerzielle Nutzung insbesondere vervielfältigt, ausgedruckt, präsentiert, verändert, bearbeitet sowie an Dritte übermittelt werden",
  "retrieved_on": "2026-07-30",
  "sha256": "<the de_bkg_dlde_by20 text_sha256 the script printed>",
  "archived_path": "data/aerial/sources/licences/de_bkg_dlde_by20@2026-07-30.txt"
}
```

`data/aerial/sources/evidence/ev_bkg_vg250_free_01.json` — this one proves VG250 specifically is free, which parent §3's exclusion of BKG's *imagery* makes worth stating separately:

```json
{
  "evidence_id": "ev_bkg_vg250_free_01",
  "url": "https://gdz.bkg.bund.de/index.php/default/digitale-geodaten/verwaltungsgebiete/verwaltungsgebiete-1-250-000-stand-01-01-vg250-01-01.html",
  "quote": "Die Daten werden geldleistungsfrei gemäß der Datenlizenz Deutschland Namensnennung 2.0 zur Verfügung gestellt.",
  "retrieved_on": "2026-07-30",
  "sha256": "<sha256 of ev_bkg_vg250_free_01.txt>",
  "archived_path": "data/aerial/sources/evidence/ev_bkg_vg250_free_01.txt"
}
```

Compute that last digest with:

```bash
python -c "import hashlib,pathlib;p=pathlib.Path('data/aerial/sources/evidence/ev_bkg_vg250_free_01.txt');print(hashlib.sha256(p.read_text(encoding='utf-8').encode()).hexdigest())"
```

- [ ] **Step 7: Register both layers in `registry.yaml`**

Add to `licences:` (paste the two `text_sha256` values the script printed):

```yaml
  natural_earth_pd:
    id: natural_earth_pd
    instrument: Public Domain (Natural Earth Terms of Use)   # NOT CC0 - design §6.5
    spdx: null
    cc_compatible_claim: null
    snapshot_id: natural_earth_pd@2026-07-30
    source_url: https://www.naturalearthdata.com/about/terms-of-use/
    text_sha256: <printed by scripts/fetch_admin_boundaries.py>
    attribution:
      # "Crediting the authors is unnecessary" - the string is the citation
      # the terms page offers, carried in the dataset card as courtesy.
      required: false
      string: "Made with Natural Earth."
    rights:
      train_research:             {decision: allow, evidence: [ev_ne_pd_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_ne_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_ne_pd_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_ne_pd_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_ne_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
  de_bkg_dlde_by20:
    id: de_bkg_dlde_by20
    instrument: Datenlizenz Deutschland - Namensnennung - Version 2.0
    spdx: null
    cc_compatible_claim: null
    snapshot_id: de_bkg_dlde_by20@2026-07-30
    source_url: https://www.govdata.de/dl-de/by-2-0
    text_sha256: <printed by scripts/fetch_admin_boundaries.py>
    attribution:
      required: true
      string: "© BKG [year] dl-de/by-2-0"
      condition: >
        Clause 2 requires the provider name, the licence name with a link to
        www.govdata.de/dl-de/by-2-0, and a reference to the dataset URI.
        Clause 3 requires modified data to be marked as modified; we derive
        region labels from the polygons, so the change note is mandatory.
    rights:
      train_research:             {decision: allow, evidence: [ev_bkg_vg250_free_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_dlde_by20_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_dlde_by20_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_dlde_by20_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_dlde_by20_commercial_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `stratification_sources:`, after `esa_worldcover`:

```yaml
  - id: natural_earth_admin1
    name: Natural Earth 1:10m Admin 1 - States, Provinces
    # gsd_m omitted: a vector boundary layer has no ground sampling distance,
    # and a plausible-looking number would be fabricated metadata.
    licence: natural_earth_pd@2026-07-30
    endpoint: "https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_1_states_provinces.zip"
    versions: ["5.1.1"]
    attribution_string: "Made with Natural Earth."
  - id: de_bkg_vg250_kreise
    name: BKG Verwaltungsgebiete 1:250 000 (VG250) - Kreise
    # Germany only. Natural Earth admin-1 gives DE its 16 Bundeslaender, which
    # would make Niedersachsen a single administrative region and cap it at
    # 20% of eu_rest (3,000 crops) against 5,712 capacity (design §7.3).
    # NOTE: parent §3 excludes BKG's DOP20 IMAGERY on AdV fee grounds. VG250 is
    # a different product, published geldleistungsfrei (ev_bkg_vg250_free_01).
    licence: de_bkg_dlde_by20@2026-07-30
    endpoint: "https://daten.gdz.bkg.bund.de/produkte/vg/vg250_ebenen_0101/aktuell/vg250_01-01.utm32s.shape.ebenen.zip"
    versions: ["0101-aktuell"]
    attribution_string: "© BKG [year] dl-de/by-2-0, Datenquellen: https://sgx.geodatenzentrum.de/web_public/gdz/datenquellen/datenquellen_vg_nuts.pdf. Verwaltungsgrenzen verändert: aus den Polygonen wurden Regionsbezeichnungen abgeleitet."
```

Add to `excluded:`, so the rejected candidates are not reconsidered from memory later:

```yaml
  eurostat_gisco_nuts: "boundary layer rejected: GISCO download terms state 'the data will not be used for commercial purposes' (verified 2026-07-30); Europe-only in any case"
  gadm: "boundary layer rejected: explicitly non-commercial licence"
```

- [ ] **Step 8: Point the pilot at the real layers**

In `data/aerial/corpus/ingest.py`, `run_ingest` already threads `boundaries` through to `build_pool`. Add the default so a production run does not silently pool nothing, immediately after `out_root = Path(out_root)`:

```python
    if boundaries is None:
        # Not optional in practice: six of the nine Wave A sources carry no
        # administrative field, so with no layer they refuse every crop.
        from data.aerial.corpus.boundaries import load_wave_a_boundaries
        boundaries = load_wave_a_boundaries()
```

The ingest tests all pass an explicit `boundaries=`, so they are unaffected and still never touch the filesystem outside `tmp_path`.

- [ ] **Step 9: Run the tests**

Run: `python -m pytest data/aerial/tests/test_corpus_boundaries.py -q`
Expected: PASS, 18 passed (3 skipped if the layers have not been built).

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 18. `test_registry_data.py` and `test_schema.py` must be unchanged and still green — the `gsd_m` change is additive.

- [ ] **Step 10: Commit**

```bash
git add scripts/fetch_admin_boundaries.py data/aerial/corpus/boundaries.py \
        data/aerial/sources/schema.py data/aerial/sources/registry.yaml \
        data/aerial/sources/licences/natural_earth_pd@2026-07-30.txt \
        data/aerial/sources/licences/natural_earth_pd@2026-07-30.json \
        data/aerial/sources/licences/de_bkg_dlde_by20@2026-07-30.txt \
        data/aerial/sources/licences/de_bkg_dlde_by20@2026-07-30.json \
        data/aerial/sources/evidence/ev_ne_pd_01.json \
        data/aerial/sources/evidence/ev_ne_commercial_01.json \
        data/aerial/sources/evidence/ev_bkg_vg250_free_01.json \
        data/aerial/sources/evidence/ev_bkg_vg250_free_01.txt \
        data/aerial/sources/evidence/ev_dlde_by20_commercial_01.json \
        data/aerial/corpus/boundaries/SOURCES.lock.json \
        data/aerial/corpus/ingest.py .gitignore \
        data/aerial/tests/test_corpus_boundaries.py
git commit -m "corpus: Natural Earth + BKG VG250 admin boundary layers, licensed and registered"
```

---

## Definition of done

- `python -m pytest data/aerial -q` passes, with roughly **+215 tests** over the 413 baseline and no existing test weakened.
- `data/aerial/corpus/` contains `lattice.py`, `candidate.py`, `attribution.py`, `boundaries.py`, `plan_pool.py`, `fetch.py`, `tile_cache.py`, `qc.py`, `dedup.py`, `ingest.py`; `scripts/fetch_admin_boundaries.py` builds and checksums the boundary layers.
- `run_ingest` on a gated registry produces `candidates.parquet` conforming to `CANDIDATE_SCHEMA`, one lossless 8-bit RGB PNG per ingested crop, a valid-mask sidecar for every partly covered crop, and `ingest_report.json` naming every refusal, cap bind, shortfall, fetch rejection, QC rejection reason and the tile-cache statistics.
- Nothing enters the pool from a product `gate.release_ready` refuses; nothing is upsampled; no crop below `MIN_VALID_FRACTION` is written; no candidate lacks a re-fetch record; no `admin_region` is country-level.
- A whole-file route reads each source sheet **once**, not once per crop: `fetch_pool` groups by tile and the 2 GiB single-flight LRU covers the rest.

## Known gaps, recorded not hidden

1. **Watermark / label / overlay detection is unavailable** (three failed attempts, unresolved). Parent §9 lists it. No check depends on it; `qc.QC_GAPS` states it and `ingest_report.json` republishes it. Consequence: a **rendered** route cannot be admitted on QC evidence alone. Wave A uses only unrendered native routes, so the pilot is unaffected.
2. **Orthorectification is only partly checked.** `check_orthorectification` measures georeferencing displacement. Building lean and mosaic smear need a reference image and are not detected.
3. **`source_file_sha256` is `None` for windowed range reads.** The re-fetch record is still complete (href + window + transform + level reconstruct the window), but exact file identity is unavailable for COG routes that never fetch the whole file.
4. **A featureless snowfield is rejected as cloud.** `check_cloud`'s texture term separates textured snow from cloud; genuinely flat white ground cannot be distinguished in one crop. Conservative direction, declared.
5. **The admin boundary layer needs two sources, and Germany is the reason.** Natural Earth 1:10m admin-1 (public domain, commercial use explicit) resolves the required unit for eight of nine Wave A countries — including Slovenia's 12 NUTS-3 statistical regions, via its `region` attribute rather than `name`. It gives Germany only the 16 Bundesländer, so `de_niedersachsen` would be one administrative region capped at 3,000 of `eu_rest`'s 15,000 against 5,712 capacity. BKG VG250's Kreise layer (dl-de/by-2-0, commercial use explicit) covers Germany. **Eurostat GISCO NUTS was checked and rejected: its terms state "the data will not be used for commercial purposes"** — the same disqualification as GADM. Both layers are registered under `stratification_sources` with archived instruments and evidence (Task 14).
6. **Natural Earth 1:10m is land-only, so a coastal or offshore crop centroid resolves to no region** and becomes a counted `admin_region_unresolved` refusal rather than a crop. Measured: a point at (13.65, 45.55) in the northern Adriatic hits no polygon. Wave A sources are land surveys, so the loss is confined to shoreline crops; if it proves material, a coastal-buffered layer is the fix, not a country fallback.
7. **The German layer is published at a rolling `aktuell` URL.** BKG republishes VG250 annually, so its checksum changes; `SOURCES.lock.json` makes that visible in git and `scripts/fetch_admin_boundaries.py --check` detects it. The Natural Earth zip is version-pinned to v5.1.1 and its sha256 is asserted, because the per-country unit table was verified against that exact build.
8. **`canonical_native_window_hash` is not stored per crop.** Registry design §7.3 defines four identifiers; the `CropCandidate` boundary interface carries three of them (`source_file_sha256` inside the re-fetch record, `canonical_crop_hash`, `geo_identity`). The fourth detects a provider re-encoding the same window and is a probe-time signal about a route, not a property of a crop, so it stays in the probe records where it already lives.

