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
| `data/aerial/corpus/plan_pool.py` | gate-filtered, seeded, cap-respecting candidate pool |
| `data/aerial/corpus/fetch.py` | one crop: native read → 1.0 m target grid → PNG + re-fetch record; plus the resumable parallel driver |
| `data/aerial/corpus/qc.py` | parent §9 rejection checks and `quality_score` |
| `data/aerial/corpus/dedup.py` | geographic then perceptual dedup, first-wins survivor |
| `data/aerial/corpus/ingest.py` | end-to-end wiring, writes `candidates.parquet` |
| `data/aerial/gate.py` (modify) | add `selectable_routes` so pool route choice cannot drift from `release_ready` |

Test files, one per module: `data/aerial/tests/test_corpus_{lattice,candidate,attribution,plan_pool,fetch,qc,dedup,ingest}.py`, plus additions to `data/aerial/tests/test_gate.py`.

## Task dependency and parallelism

- Tasks 1, 2, 3, 4 are mutually independent — **parallel-safe**.
- Tasks 8 and 9 (`qc.py`) depend on nothing in this plan except `probe/checks.py`; they are **parallel-safe with Tasks 1–7**, but 9 must follow 8 (same file).
- Task 5 requires 1, 2, 3, 4. Task 6 requires 5 and 2. Task 7 requires 6.
- Task 10 requires 2. Task 11 requires 10 (same file).
- Task 12 requires everything.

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
        provider="GURS", survey_id="dof050:SI-000:2023", admin_region="SI-000",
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

### Task 3: Provider, survey and administrative region — resolved or fail-closed

`CropCandidate` carries `provider`, `survey_id` and `admin_region`, and §7.2's anti-dominance caps are computed over them. None of the three exists in `registry.yaml`'s schema, and none may be invented. This module resolves what it can from evidence and degrades to a conservative, explicitly-labelled `unknown` group otherwise — which makes the cap bind *harder*, never softer.

**Files:**
- Create: `data/aerial/corpus/attribution.py`
- Test: `data/aerial/tests/test_corpus_attribution.py`

**Interfaces:**
- Consumes: `data.aerial.types.SourceTile`.
- Produces: `UnknownProviderError`, `PROVIDER_BY_SOURCE`, `provider_for(source_id) -> str`, `AdminRegionResolver` (Protocol with `region_for(tile, centroid_lonlat) -> str | None`), `ConstantRegion(region)`, `TileIdPatternRegion(pattern)`, `GeoJsonRegion(features, property_name)`, `ADMIN_RESOLVERS: dict[str, AdminRegionResolver]`, `admin_region_for(source_id, tile, centroid_lonlat, *, country) -> str`, `survey_id_for(product_id, admin_region, acquired_start) -> str`.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_attribution.py`:

```python
"""provider / survey_id / admin_region derivation (design §7.2 caps).

No network: the GeoJSON polygons are built inline.

    python -m pytest data/aerial/tests/test_corpus_attribution.py -v
"""
from __future__ import annotations

import re
from datetime import date

import pytest

from data.aerial.corpus.attribution import (
    ADMIN_RESOLVERS, PROVIDER_BY_SOURCE, ConstantRegion, GeoJsonRegion,
    TileIdPatternRegion, UnknownProviderError, admin_region_for, provider_for,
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


def test_provider_is_the_organisation_not_the_source_id():
    assert provider_for("us_naip") == "USDA FSA/APFO"
    assert provider_for("si_dof") == "GURS"
    assert PROVIDER_BY_SOURCE["ch_swisstopo"] == "swisstopo"


def test_an_unregistered_source_fails_closed():
    """A new source must not slip into the corpus with an invented provider:
    the provider cap is computed over this value."""
    with pytest.raises(UnknownProviderError, match="cn_unknown"):
        provider_for("cn_unknown")


def test_tile_id_pattern_resolver_extracts_the_state():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(), (-94.0, 44.0)) == "mn"


def test_tile_id_pattern_resolver_returns_none_when_it_does_not_match():
    r = TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_"))
    assert r.region_for(_tile(tile_id="something-else"), (-94.0, 44.0)) is None


def test_constant_resolver_returns_its_region():
    assert ConstantRegion("SI").region_for(_tile(), (14.5, 46.0)) == "SI"


def _geojson():
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "west"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]]}},
        {"type": "Feature", "properties": {"name": "east"},
         "geometry": {"type": "Polygon", "coordinates": [
             [[10.0, 0.0], [20.0, 0.0], [20.0, 10.0], [10.0, 10.0], [10.0, 0.0]]]}},
    ]}


def test_geojson_resolver_finds_the_containing_polygon():
    r = GeoJsonRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (5.0, 5.0)) == "west"
    assert r.region_for(_tile(), (15.0, 5.0)) == "east"


def test_geojson_resolver_returns_none_outside_every_polygon():
    r = GeoJsonRegion(_geojson(), property_name="name")
    assert r.region_for(_tile(), (50.0, 50.0)) is None


def test_admin_region_uses_the_registered_resolver():
    assert admin_region_for("us_naip", _tile(), (-94.0, 44.0), country="US") == "US-MN"


def test_admin_region_degrades_to_a_named_unknown_group():
    """Not a guess and not a crash: one conservative bucket per country, which
    makes the 20% region cap bind harder rather than softer."""
    got = admin_region_for("us_naip", _tile(tile_id="no-state-here"),
                           (-94.0, 44.0), country="US")
    assert got == "US-unknown"


def test_admin_region_of_a_source_with_no_resolver_is_the_country_unknown_bucket():
    got = admin_region_for("nowhere", _tile(source_id="nowhere"), (0.0, 0.0),
                           country="XX")
    assert got == "XX-unknown"


def test_every_registered_provider_source_has_an_admin_resolver_or_is_documented():
    """A source with a provider but no resolver silently collapses to one
    region bucket; that is permitted but must be a deliberate entry, not an
    oversight."""
    missing = set(PROVIDER_BY_SOURCE) - set(ADMIN_RESOLVERS)
    assert missing == set(), f"sources with no admin resolver: {sorted(missing)}"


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
"""Provider, survey and administrative region (design §7.2).

The three anti-dominance caps that are not simple counts - provider <= 50% of
the block target, survey <= 15%, administrative region <= 20% - are computed
over values that registry.yaml does not carry. None of them may be invented:
a fabricated region would make the geographic-spread cap report a spread that
does not exist.

The rules here are therefore:

  * `provider` is a hand-authored table keyed by source id. A source that is
    not in the table raises, so a newly added source cannot enter the corpus
    with a guessed organisation.
  * `admin_region` is resolved by a per-source resolver over evidence the tile
    actually carries (an id pattern, a constant, or point-in-polygon against
    supplied first-level admin polygons). When no resolver fires, the value is
    the explicit "<country>-unknown" bucket - one bucket per country, which
    makes the 20% cap bind HARDER than a correct answer would, never softer.
  * `survey_id` is programme x region x year. An undated tile joins one
    "undated" survey per region, again the conservative direction.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Mapping, Protocol

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from data.aerial.types import SourceTile


class UnknownProviderError(KeyError):
    pass


# Organisation actually responsible for the imagery, as it must appear in the
# dataset card's attribution. Keyed by registry source id. Wave A ids that are
# not yet in registry.yaml are listed here so that adding the registry entry
# does not also require editing this table.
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
class ConstantRegion:
    """For a product whose whole extent is one first-level admin unit."""
    region: str

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        return self.region


@dataclass(frozen=True)
class TileIdPatternRegion:
    """Region carried by the tile id itself. The pattern must expose a named
    group `region`; NAIP item ids begin with the two-letter state code."""
    pattern: re.Pattern

    def region_for(self, tile: SourceTile,
                   centroid_lonlat: tuple[float, float]) -> str | None:
        m = self.pattern.search(tile.tile_id)
        return m.group("region") if m else None


class GeoJsonRegion:
    """Point-in-polygon against first-level admin polygons in WGS84.

    `features` is a parsed GeoJSON FeatureCollection; nothing is downloaded
    here, so the caller decides where the boundary file comes from and the
    tests build one inline.
    """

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


# Per-source admin resolvers. A source present in PROVIDER_BY_SOURCE but
# absent here would collapse to one region bucket by accident; the test suite
# asserts the two tables agree, so every entry is deliberate.
ADMIN_RESOLVERS: dict[str, AdminRegionResolver] = {
    "us_naip": TileIdPatternRegion(re.compile(r"^(?P<region>[a-z]{2})_m_")),
    "si_dof": ConstantRegion("000"),          # SI is a single first-level unit
    "at_basemap": ConstantRegion("unknown"),  # rendered mosaic, no per-tile Land
    "ch_swisstopo": ConstantRegion("unknown"),
    "nz_linz": TileIdPatternRegion(re.compile(r"^(?P<region>[a-z-]+?)_\d{4}")),
    "de_niedersachsen": ConstantRegion("NI"),
    "es_pnoa": ConstantRegion("unknown"),
    "nl_pdok": ConstantRegion("unknown"),
    "it_fvg": ConstantRegion("FVG"),
}


def admin_region_for(source_id: str, tile: SourceTile,
                     centroid_lonlat: tuple[float, float], *, country: str) -> str:
    """`<country>-<region>`, or `<country>-unknown` when nothing resolves."""
    resolver = ADMIN_RESOLVERS.get(source_id)
    region = resolver.region_for(tile, centroid_lonlat) if resolver is not None else None
    if not region:
        region = "unknown"
    return f"{country}-{region.upper() if len(region) <= 3 else region}"


def survey_id_for(product_id: str, admin_region: str,
                  acquired_start: date | None) -> str:
    """Programme x region x year (design §7.2). An undated tile joins one
    'undated' survey per region rather than being spread across guessed
    years, which makes the 15% survey cap bind harder."""
    year = str(acquired_start.year) if acquired_start is not None else "undated"
    return f"{product_id}:{admin_region}:{year}"
```

Note on `admin_region_for`'s casing rule: NAIP's `mn` becomes `US-MN`; `unknown` (7 characters) stays lowercase, giving `US-unknown`; `FVG` stays `IT-FVG`. This is what the tests pin.

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_attribution.py -q`
Expected: PASS, 14 passed.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 14.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/attribution.py data/aerial/tests/test_corpus_attribution.py
git commit -m "corpus: provider/survey/admin-region derivation, fail-closed (design §7.2)"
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
- Consumes: `gate.selectable_routes`, `gate.release_ready`, `gate.DEFAULT_USES`; `lattice.crop_cells_within`, `cell_bbox`, `cell_centre`, `crop_id`, `spatial_cell_id_for`, `split_block_id_for`; `attribution.provider_for`, `admin_region_for`, `survey_id_for`, `UnknownProviderError`; `candidate.BLOCKS`; `types.SourceTile`.
- Produces: `PILOT_CROPS = 50_000`, `PILOT_BLOCK_SHARES`, `POOL_OVERBUILD = 1.7`, `pool_targets(...) -> dict[str, int]`, `PoolCaps`, `DEFAULT_POOL_CAPS`, `PoolEntry`, `PoolRefusal`, `PoolResult`, `DuplicateProductIdError`, `assert_unique_product_ids(registry)`, `build_pool(...) -> PoolResult`.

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
                     targets={"si_neighbours": 100}, seed=7)
    assert res.entries == ()
    assert any(r.reason.startswith("not_release_ready") for r in res.refusals)


def test_an_unprobed_product_contributes_no_crops(tmp_path):
    res = build_pool(registry=_registry(), probe_store=ProbeStore(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(2)},
                     targets={"si_neighbours": 100}, seed=7)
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
                     targets={"si_neighbours": 20}, seed=7)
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
                     targets={"si_neighbours": 4}, seed=7)
    e = res.entries[0]
    assert e.provider == "GURS"
    assert e.admin_region == "SI-000"
    assert e.survey_id == "dof050:SI-000:2023"
    assert e.licence_ref == "lic@2026-07-29"
    assert e.route_id == "cog" and e.route_rendered is False
    assert e.native_gsd_m == 0.5 and e.delivered_gsd_m == 0.5
    assert e.geometry == "ortho" and e.declared_bands == ("R", "G", "B")


def test_centroid_is_wgs84_longitude_latitude(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 1}, seed=7)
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
                     targets={"si_neighbours": 10}, seed=7)
    assert res.entries == ()
    assert any(r.reason == "tile_crs_not_projected" for r in res.refusals)


# ── caps ──────────────────────────────────────────────────────────────────────
def test_source_tile_cap_is_four(tmp_path):
    assert DEFAULT_POOL_CAPS.source_tile_max == 4
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 1000}, seed=7)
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
                     targets={"si_neighbours": 10_000}, caps=caps, seed=7)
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
                     targets={"naip": 10_000}, caps=caps, seed=7)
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
                     targets={"naip": 100}, seed=7)
    assert len(res.entries) == 100          # 100 > 50% of the target
    assert res.cap_binds.get("provider", 0) == 0


def test_provider_cap_binds_at_half_the_block_target(tmp_path):
    """Survey and region are relaxed so the provider cap is the one under
    test: with a single source, all 60 tiles share one survey and one region,
    and those tighter caps would otherwise bind first."""
    caps = PoolCaps(survey_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7)
    assert len(res.entries) == 50           # one provider, capped at 50%
    assert res.cap_binds["provider"] > 0
    assert res.shortfalls["si_neighbours"] == 50


def test_survey_cap_binds_at_fifteen_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, admin_region_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7)
    assert len(res.entries) == 15
    assert res.cap_binds["survey"] > 0


def test_admin_region_cap_binds_at_twenty_percent(tmp_path):
    caps = PoolCaps(provider_fraction=1.0, survey_fraction=1.0)
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(60)},
                     targets={"si_neighbours": 100}, caps=caps, seed=7)
    assert len(res.entries) == 20
    assert res.cap_binds["admin_region"] > 0


def test_shortfall_names_every_underfilled_block(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(1)},
                     targets={"si_neighbours": 500, "naip": 200}, seed=7)
    assert res.shortfalls["naip"] == 200
    assert res.shortfalls["si_neighbours"] > 0


# ── determinism ───────────────────────────────────────────────────────────────
def test_the_same_seed_gives_the_same_pool(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, **kw)
    b = build_pool(seed=11, **kw)
    assert [e.crop_id for e in a.entries] == [e.crop_id for e in b.entries]


def test_a_different_seed_gives_a_different_spread_under_the_same_caps(tmp_path):
    kw = dict(registry=_registry(), probe_store=_store(tmp_path),
              tiles_by_product={("si_dof", "dof050"): _tiles(6)},
              targets={"si_neighbours": 20})
    a = build_pool(seed=11, **kw)
    b = build_pool(seed=12, **kw)
    assert {e.crop_id for e in a.entries} != {e.crop_id for e in b.entries}
    assert len(a.entries) == len(b.entries)


def test_entries_are_unique(tmp_path):
    res = build_pool(registry=_registry(), probe_store=_store(tmp_path),
                     tiles_by_product={("si_dof", "dof050"): _tiles(6)},
                     targets={"si_neighbours": 24}, seed=7)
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
    UnknownProviderError, admin_region_for, provider_for, survey_id_for,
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


def _candidates_for_product(src, prod, route, tiles, refusals) -> list[PoolEntry]:
    out: list[PoolEntry] = []
    country = src.countries[0] if src.countries else "XX"
    try:
        provider = provider_for(src.id)
    except UnknownProviderError as exc:
        refusals.append(PoolRefusal(src.id, prod.id, f"unknown_provider: {exc}"))
        return out
    for tile in tiles:
        if not CRS.from_user_input(tile.tile_crs).is_projected:
            refusals.append(PoolRefusal(src.id, prod.id, "tile_crs_not_projected"))
            continue
        for cell in crop_cells_within(tile.tile_crs, tile.bbox):
            bbox = cell_bbox(cell)
            cx, cy = cell_centre(cell)
            lon_min, lat_min, lon_max, lat_max = transform_bounds(
                tile.tile_crs, "EPSG:4326", *bbox)
            admin_region = admin_region_for(src.id, tile, ((lon_min + lon_max) / 2.0,
                                                           (lat_min + lat_max) / 2.0),
                                            country=country)
            out.append(PoolEntry(
                crop_id=crop_id(prod.id, cell),
                source_id=src.id, product_id=prod.id, route_id=route.id,
                tile_id=tile.tile_id, block=src.block, provider=provider,
                survey_id=survey_id_for(prod.id, admin_region, tile.acquired_start),
                admin_region=admin_region, crs=tile.tile_crs, bbox=bbox,
                centroid_lonlat=((lon_min + lon_max) / 2.0, (lat_min + lat_max) / 2.0),
                spatial_cell_id=spatial_cell_id_for(tile.tile_crs, cx, cy),
                split_block_id=split_block_id_for(tile.tile_crs, cx, cy),
                native_gsd_m=tile.native_gsd_m, delivered_gsd_m=route.delivered_gsd_m,
                acquired_start=tile.acquired_start, acquired_end=tile.acquired_end,
                acquired_precision=tile.acquired_precision,
                licence_ref=prod.licence, route_rendered=route.rendered,
                geometry=prod.geometry, declared_bands=tuple(prod.bands),
                href=tile.href, tile=tile))
    return out


def build_pool(*, registry: Registry, probe_store, tiles_by_product,
               targets: Mapping[str, int], seed: int,
               caps: PoolCaps = DEFAULT_POOL_CAPS,
               uses: Sequence[str] = DEFAULT_USES) -> PoolResult:
    """Enumerate candidate crops, deterministically, under the pool caps.

    `tiles_by_product` maps `(source_id, product_id)` to the discovered
    `SourceTile`s for that product. Discovery is the caller's job: it is the
    only part that touches the network, and keeping it out of here is what
    lets the pool be tested offline and replayed byte-for-byte from a stored
    tile list.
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
            candidates.extend(
                _candidates_for_product(src, prod, routes[0], tiles, refusals))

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
Expected: PASS, 21 passed.

If `test_source_tile_cap_is_four` reports fewer than 24 entries, the cause is the survey/region cap binding first (all six tiles share one survey when their dates match). The fixture gives every tile the same date deliberately; with `targets={"si_neighbours": 1000}` the fraction caps are 500/150/200 and cannot bind before 24. Do not relax a cap to make a test pass — re-read the arithmetic.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: all pass, total up 21.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/plan_pool.py data/aerial/tests/test_corpus_plan_pool.py
git commit -m "corpus: deterministic candidate pool behind the release gate, under §7.2 caps (D3)"
```
