# Corpus Selection and Packaging (Phase 1b) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a labelled candidate-crop pool into the 50,000-crop pilot corpus — measured land-cover and scene labels, an honest season, a deterministic quota allocation with a named-cap shortfall report, geographically blocked splits, a `ccr_v1` concept record per crop, and a packaged release with manifests and a dataset card.

**Architecture:** Everything here reads one frozen `CropCandidate` Parquet table produced by the ingest half of the pipeline and never mutates it. Labels are computed into separate per-crop tables (`CoverLabel`, `SceneLabel`, season string). A single deterministic allocator turns labels + quotas + caps into a selected crop-id set plus a machine-readable shortfall report; splits, the concept record and packaging consume that set. No stage in this plan fetches imagery; the only network paths are the ESA WorldCover raster read and the RemoteCLIP checkpoint download, both behind injected callables so unit tests never touch the network.

**Tech Stack:** Python 3.11, numpy 2.3, rasterio 1.4 (+ `rasterio.warp.transform` for CRS transforms), pyarrow 24 (Parquet), open_clip_torch 3.3 + torch 2.11 (RemoteCLIP, integration path only), huggingface_hub 0.36 (checkpoint download, integration path only), boto3 1.42 (anonymous S3), PyYAML 6.0, Pillow 12, pytest 9.1.

## Authorities

- `Sd35l_aerial_dataset_v1.3.md` — the frozen parent spec. Referred to as **parent §N**.
- `docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md` — the Phase 1 design. Referred to as **design §N** / **design DN**. Its **§7 is the controlling scope**: this plan builds the 50,000-crop pilot, not the parent's 250,000.

## Global Constraints

- **Package root is `data/aerial/corpus/`.** Tests live at `data/aerial/tests/test_corpus_*.py`, flat, matching the existing `data/aerial/tests/` layout. There is no `pyproject.toml`; the interpreter is `/ceph/grid/home/jd3099/venvs/satellite_upscaling/bin/python`, on `PATH` as `python`.
- **Test baseline is 415 passing**, measured `python -m pytest data/aerial -q` on 2026-07-30. Every task ends green on the full suite. No existing test, gate, threshold, licence requirement or cap may be weakened to make anything here fit.
- **Pilot total is 50,000 crops** = 52,429 km². Block shares: `si_neighbours` 0.20, `eu_rest` 0.30, `naip` 0.35, `southern` 0.15 (design §7.1).
- **Scene family shares** (parent §7): agriculture 0.22, forest 0.18, rural_village 0.15, suburban 0.12, dense_urban 0.08, industrial 0.07, transport 0.05, water 0.05, mountain 0.04, construction 0.04.
- **Block shares are enforced within each scene family.** `target[block][family] = 50_000 × block_share × family_share`, made integral by largest-remainder apportionment. The 40 cells sum to exactly 50,000.
- **Caps** (design §7.2), hard upper bounds, evaluated incrementally, every binding one named in the shortfall report: provider ≤ 50% of block target; survey ≤ 15%; administrative region ≤ 20%; source tile ≤ 4 crops; spatial cell (10 km) ≤ 12 crops but **≤ 30 for `si_neighbours`**; ≥ 2 km between selected crop centres.
- **The provider cap does not apply to `naip` or `southern`** — parent §3 defines those blocks as single programmes. This must be stated in the dataset card, not left implicit.
- **RemoteCLIP is not ground truth** (parent §7). The primary family is RemoteCLIP's argmax *only when* ESA WorldCover proportions are consistent with it; otherwise the crop is `family_disputed` and is excluded from quota units while keeping its secondary labels. The consistency predicates are **data in one YAML table**, never code.
- **Season is reported, never fabricated** (design §7.4). `season.py` is a thin adapter over `data/aerial/acquisition.py`; it never re-implements the rules. `"unknown"` is a first-class label. **The pilot never claims winter coverage** — parent §8's "all seasons represented" is recorded as a quantified shortfall.
- **A statistic the pilot cannot produce is a shortfall, and is reported as one** (design §7.5). This binds `ccr.py` (no DEM, no Sentinel-2 SCL, no material labels) as hard as it binds the allocator.
- **Metadata is NOT caption content** (parent §11). GSD, season/date, style/provider and region block live in the `ccr_v1` record's `metadata` section, never in a caption slot. No VLM anywhere. No object counts.
- **Determinism.** Same candidate table + same seed ⇒ same corpus. Every ordering has an explicit total tie-break; tar shards are byte-reproducible.
- **`gate.release_ready` is called again at packaging** (design §5 invariant 1). A licence snapshot can change between pool construction and packaging; refusal raises, it does not warn.
- **No unit test touches the network.** WorldCover rasters and RemoteCLIP embeddings are synthesised in memory. The checkpoint download and the live S3 read are reachable only through `python -m` entry points, following the existing `data/aerial/probe/measure_*.py` convention (live code in the module, tests fully stubbed).
- **One commit per task, full suite green before each commit.**

## Prerequisite — the boundary this plan consumes

`data/aerial/corpus/candidate.py` is produced by the **ingest plan** (`lattice.py`, `plan_pool.py`, `fetch.py`, `qc.py`, `dedup.py`), which is written and executed separately. It defines a frozen dataclass `CropCandidate` with exactly these fields, written as one Parquet table:

```
crop_id, source_id, product_id, route_id, tile_id, block, provider, survey_id,
admin_region, crs, bbox, centroid_lonlat, spatial_cell_id, split_block_id,
geo_identity, canonical_crop_hash, native_gsd_m, delivered_gsd_m, acquired_start,
acquired_end, acquired_precision, valid_fraction, qc_status, qc_reasons,
quality_score, dedup_group, dedup_survivor, png_path, provenance, licence_ref,
route_rendered
```

**Task 1 cannot start until that file exists.** Task 1's first step is a contract test that pins the field set, so any drift in the ingest half fails loudly here rather than silently mis-selecting.

Field semantics this plan relies on, and which the ingest half must honour:

| Field | Requirement |
|---|---|
| `centroid_lonlat` | `(lon, lat)` in WGS84 degrees, in that order. Both the 2 km separation cap and the 10 km split buffer are computed from it. |
| `spatial_cell_id` | identifies a 10 km × 10 km cell; opaque string, only ever compared for equality. |
| `split_block_id` | identifies a 20 km × 20 km split block; opaque string, only ever hashed and compared for equality. |
| `admin_region` | **sub-national** granularity (SI statistical region, CH canton, DE Land, IT province, US state, NZ region). See Risk R3 — country granularity makes `si_neighbours` infeasible. |
| `survey_id` | programme × region × year, per design §7.2. |
| `quality_score` | higher is better; the allocator's fill order. |
| `qc_status` | `"pass"` for admissible crops; anything else is excluded and counted. |
| `provenance` | a `data.aerial.types.Provenance`. A row with `None` here is a bug, and packaging refuses it (design §5 invariant 4). |

## Decisions made in this plan

These are decisions the design left to the implementer. Each is recorded here, tested, and repeated in the dataset card.

**S1 — Validation and test are capped at 600 crops each for the pilot.**
Parent §2/§10 caps val and test at 3,000 each for a 250,000-crop corpus (1.2% each), with surplus going to train. At 50,000 crops the 5% hash weight yields only ~2,500 crops per eval split *before* buffer discard, so a 3,000 cap would never bind — the parent's cap semantics ("surplus goes to train") would be silently lost and eval would become whatever the hash happened to produce. Scaling the parent's ratio exactly (3,000 / 250,000 = 1.2%) gives **600**, which keeps the cap live, keeps the surplus-to-train rule meaningful, and leaves the scarce `eu_rest` and `si_neighbours` ground in train, where the pilot is supply-tight (Risk R1). Recorded as `PILOT_EVAL_CAP = 600`.
*Accepted cost, stated in the dataset card:* distributional metrics that need ≥ 2,000 samples (FID and relatives) are not reliably estimable on a 600-crop eval split. The parent's own gate probe (§12: nadir geometry, roof-scale statistics, road-width distribution, canopy radial PSD) aggregates per-crop statistics, which 600 crops support. Any FID-style number reported on the pilot must carry its sample size.

**S2 — The 10 km split buffer is enforced between crops, not between block polygons.**
Design D2 discards a crop within 10 km of a *block* assigned to a different split. This plan discards a crop within 10 km of a *crop* assigned to a different split, using exact great-circle distance. Rationale: (a) it needs no knowledge of `split_block_id`'s internal format, which the ingest half owns; (b) it is strictly at least as strong wherever crops exist, and the buffer exists to prevent leakage between crops, not between empty ground; (c) it yields a directly auditable statistic — the measured minimum inter-split distance — which the split manifest reports and a test asserts is ≥ 10,000 m.

**S3 — Eval-cap surplus is returned to train at whole-block granularity, not per crop.**
Moving individual surplus crops from a val block into train would place train crops inside a val block and reintroduce exactly the leakage §10 forbids. Whole val/test *blocks* are demoted to train (deterministic order) until the remaining count fits the cap; only the final within-block balanced subsample drops crops, and those drops are counted as `eval_cap_drop` in the QC report rather than moved.

**S4 — The transition-entropy threshold is 1.0 bit of Shannon entropy over WorldCover class proportions.**
Parent §7 asks for "land-cover proportion entropy above threshold" without fixing the threshold. 1.0 bit is exactly a balanced two-class crop; a single-class crop scores 0, a 90/10 crop scores 0.469. It is recorded as `TRANSITION_ENTROPY_BITS`, reported in the dataset card, and the achieved fraction is reported whether or not it clears 30%.

**S5 — `data/aerial/corpus/proximity.py` is added, outside the design's module map.**
Both the 2 km separation cap (`allocate.py`) and the 10 km split buffer (`splits.py`) need incremental radius queries over lon/lat points. One 90-line module with one responsibility, shared by two, beats two copies.

**S6 — `family_disputed` crops are labelled and reported, but do not ship in the pilot.**
Design D5 says a disputed crop is "excluded from quota units while remaining available as a secondary-labelled extra". For the pilot the corpus *is* the quota table — exactly 50,000 crops in 40 cells — so shipping non-quota extras would break the one property the whole allocation rests on. Disputed crops therefore keep their `SceneLabel` (with `dispute_reason` and secondary families), stay in the candidate table, and are counted in the QC report under `excluded_family_disputed`, but no shard contains one. Admitting them as a labelled extra set is a V2 decision, not a pilot one.

---

## File Structure

| Path | Responsibility |
|---|---|
| `data/aerial/corpus/__init__.py` | package marker |
| `data/aerial/corpus/proximity.py` | `haversine_m`, `SpatialIndex` — incremental radius queries on lon/lat (S5) |
| `data/aerial/corpus/label_cover.py` | ESA WorldCover key naming, area-weighted class proportions, transition entropy → `CoverLabel` |
| `data/aerial/corpus/scene_families.yaml` | the one auditable table: family ids, shares, RemoteCLIP prompts, WorldCover consistency predicates, posterior thresholds |
| `data/aerial/corpus/label_scene.py` | family table loader, RemoteCLIP posterior, two-source agreement → `SceneLabel` |
| `data/aerial/corpus/season.py` | per-crop adapter over `data/aerial/acquisition.py`, season statistics, winter shortfall |
| `data/aerial/corpus/allocate.py` | quota apportionment, `CapLedger`, greedy fill, within-block re-apportionment, entropy repair, shortfall report |
| `data/aerial/corpus/splits.py` | 90/5/5 block hash, whole-block demotion to the eval cap, buffer discard, within-split balance |
| `data/aerial/corpus/ccr.py` | `ccr_v1` structured concept record with per-field provenance |
| `data/aerial/corpus/package.py` | tar shards, Parquet table, licence/source/route/QC/distribution/split/shortfall manifests, dataset card, second gate call |
| `data/aerial/tests/corpus_factory.py` | shared `CropCandidate` / label factories for every test in this plan |
| `data/aerial/tests/test_corpus_*.py` | one test module per corpus module |

**Parallel-safety.** After Task 1: Tasks 2, 3, 4, 6 are parallel-safe (disjoint files). Task 5 depends on Task 4 (same file). Tasks 7 → 8 → 9 → 10 all edit `allocate.py` and must run in sequence. Task 11 (`splits.py`) is parallel-safe with 7–10 once Task 2 has landed. Task 12 (`ccr.py`) is parallel-safe with 7–11 once Tasks 3, 5 and 6 have landed. Tasks 13 and 14 are last and sequential.

---

## Task 1: Corpus package skeleton and the candidate contract

**Files:**
- Create: `data/aerial/corpus/__init__.py`
- Create: `data/aerial/tests/corpus_factory.py`
- Test: `data/aerial/tests/test_corpus_contract.py`

**Interfaces:**
- Consumes: `data.aerial.corpus.candidate.CropCandidate` (ingest half), `data.aerial.types.Provenance`.
- Produces: `make_provenance(**overrides) -> Provenance`, `make_candidate(**overrides) -> CropCandidate`, `make_pool(n, **overrides) -> tuple[CropCandidate, ...]`, `lonlat_for(x, y, *, x0, y0) -> tuple[float, float]`, and the module constant `EXPECTED_CANDIDATE_FIELDS: tuple[str, ...]`.

- [ ] **Step 1: Write the failing contract test**

Create `data/aerial/tests/test_corpus_contract.py`:

```python
"""The boundary between the ingest half of the corpus pipeline and the
selection half. `CropCandidate` is frozen by the ingest plan; this module
pins its field set so that drift there fails here, loudly, instead of
silently mis-selecting crops.

    python -m pytest data/aerial/tests/test_corpus_contract.py -v
"""
from __future__ import annotations

import dataclasses

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.tests.corpus_factory import (
    EXPECTED_CANDIDATE_FIELDS, make_candidate, make_pool,
)


def test_candidate_has_exactly_the_agreed_fields():
    actual = tuple(f.name for f in dataclasses.fields(CropCandidate))
    assert actual == EXPECTED_CANDIDATE_FIELDS


def test_candidate_is_frozen():
    """A candidate that later stages can mutate is a candidate whose labels
    and QC verdict cannot be trusted at packaging time."""
    c = make_candidate()
    assert dataclasses.is_dataclass(c)
    try:
        object.__setattr__  # sanity: frozen dataclasses raise on assignment
        c.quality_score = 1.0
    except dataclasses.FrozenInstanceError:
        return
    raise AssertionError("CropCandidate must be a frozen dataclass")


def test_factory_pool_is_deterministic_and_separated():
    a = make_pool(9)
    b = make_pool(9)
    assert [c.crop_id for c in a] == [c.crop_id for c in b]
    assert len({c.crop_id for c in a}) == 9
    # Default 3 km step keeps the pool clear of the 2 km separation cap.
    lons = sorted(c.centroid_lonlat[0] for c in a)
    assert lons[1] - lons[0] > 0.0
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_contract.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.tests.corpus_factory'` (and, if the ingest half has not landed, `No module named 'data.aerial.corpus.candidate'`, which is the prerequisite gate).

- [ ] **Step 3: Create the package marker**

Create `data/aerial/corpus/__init__.py`:

```python
"""Phase 1 corpus pipeline: which crops ship, and how they are packaged.

Nothing in this package may bypass `data.aerial.gate.release_ready`
(design §5 invariant 1).
"""
```

- [ ] **Step 4: Write the factory**

Create `data/aerial/tests/corpus_factory.py`:

```python
"""Deterministic `CropCandidate` and label factories shared by every corpus
test. No test may build a candidate by hand: the field set is a contract
(test_corpus_contract.py) and one construction site keeps it that way.
"""
from __future__ import annotations

import math
from datetime import date

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.types import Provenance

EXPECTED_CANDIDATE_FIELDS = (
    "crop_id", "source_id", "product_id", "route_id", "tile_id", "block",
    "provider", "survey_id", "admin_region", "crs", "bbox", "centroid_lonlat",
    "spatial_cell_id", "split_block_id", "geo_identity", "canonical_crop_hash",
    "native_gsd_m", "delivered_gsd_m", "acquired_start", "acquired_end",
    "acquired_precision", "valid_fraction", "qc_status", "qc_reasons",
    "quality_score", "dedup_group", "dedup_survivor", "png_path",
    "provenance", "licence_ref", "route_rendered",
)

# A metre-per-degree constant good enough to turn synthetic projected
# coordinates into synthetic lon/lat. Tests assert on distances of 2 km and
# 10 km, where a spherical approximation is exact to well under a metre.
_M_PER_DEG = math.pi * 6_371_007.181 / 180.0
ORIGIN_LON = 15.0
ORIGIN_LAT = 46.0


def lonlat_for(x: float, y: float, *, x0: float = 500_000.0,
               y0: float = 5_100_000.0) -> tuple[float, float]:
    lat = ORIGIN_LAT + (y - y0) / _M_PER_DEG
    lon = ORIGIN_LON + (x - x0) / (_M_PER_DEG * math.cos(math.radians(ORIGIN_LAT)))
    return (lon, lat)


def make_provenance(**overrides) -> Provenance:
    fields = dict(
        source_id="us_naip", product_id="naip_60cm", route_id="pc_blob",
        tile_id="m_4409516_ne_15_060_20220714", native_window=(0, 0, 1707, 1707),
        level=None,
        transform=(0.6, 0.0, 500_000.0, 0.0, -0.6, 5_101_024.0),
        crs="EPSG:26915", source_file_sha256="a" * 64,
        licence_ref="us_naip_pd_attrib@2026-07-29", route_rendered=False,
        delivered_gsd_m=0.6,
    )
    fields.update(overrides)
    return Provenance(**fields)


def make_candidate(**overrides) -> CropCandidate:
    x, y = overrides.pop("x", 500_000.0), overrides.pop("y", 5_100_000.0)
    fields = dict(
        crop_id="crop_00000", source_id="us_naip", product_id="naip_60cm",
        route_id="pc_blob", tile_id="tile_0000", block="naip", provider="usda",
        survey_id="naip_ia_2022", admin_region="US-IA", crs="EPSG:26915",
        bbox=(x, y, x + 1024.0, y + 1024.0),
        centroid_lonlat=lonlat_for(x + 512.0, y + 512.0),
        spatial_cell_id=f"naip:{int(x // 10_000)}:{int(y // 10_000)}",
        split_block_id=f"naip:{int(x // 20_000)}:{int(y // 20_000)}",
        geo_identity="g" * 64, canonical_crop_hash="c" * 64,
        native_gsd_m=0.6, delivered_gsd_m=0.6,
        acquired_start=date(2022, 7, 14), acquired_end=date(2022, 7, 14),
        acquired_precision="day", valid_fraction=1.0, qc_status="pass",
        qc_reasons=(), quality_score=0.9, dedup_group="d0",
        dedup_survivor=True, png_path="crops/crop_00000.png",
        provenance=make_provenance(), licence_ref="us_naip_pd_attrib@2026-07-29",
        route_rendered=False,
    )
    fields.update(overrides)
    return CropCandidate(**fields)


def make_pool(n: int, *, block: str = "naip", provider: str = "usda",
              prefix: str | None = None, x0: float = 500_000.0,
              y0: float = 5_100_000.0, step: float = 3_000.0,
              per_row: int = 25, tile_size: int = 4, **overrides
              ) -> tuple[CropCandidate, ...]:
    """A grid of `n` candidates `step` metres apart. The 3 km default keeps
    the pool clear of the 2 km separation cap; pass a smaller step to make
    that cap bind on purpose."""
    tag = prefix if prefix is not None else block
    out = []
    for i in range(n):
        col, row = i % per_row, i // per_row
        x, y = x0 + col * step, y0 + row * step
        out.append(make_candidate(
            crop_id=f"{tag}_{i:05d}", block=block, provider=provider, x=x, y=y,
            spatial_cell_id=f"{tag}:{int(x // 10_000)}:{int(y // 10_000)}",
            split_block_id=f"{tag}:{int(x // 20_000)}:{int(y // 20_000)}",
            tile_id=f"{tag}_tile_{i // tile_size:04d}",
            png_path=f"crops/{tag}_{i:05d}.png",
            **overrides))
    return tuple(out)
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_contract.py -v`
Expected: PASS, 3 tests.

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `418 passed` (415 baseline + 3).

- [ ] **Step 7: Commit**

```bash
git add data/aerial/corpus/__init__.py data/aerial/tests/corpus_factory.py \
        data/aerial/tests/test_corpus_contract.py
git commit -m "corpus: pin the CropCandidate contract and add the shared test factory

The selection half consumes a frozen dataclass the ingest half owns. A
contract test on the exact field set turns drift there into a loud failure
here instead of a silent mis-selection."
```

---

## Task 2: `proximity.py` — incremental radius queries on lon/lat

**Files:**
- Create: `data/aerial/corpus/proximity.py`
- Test: `data/aerial/tests/test_corpus_proximity.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `haversine_m(lon_a, lat_a, lon_b, lat_b) -> float`; `class SpatialIndex(radius_m: float)` with `add(key: str, lon: float, lat: float) -> None`, `remove(key: str) -> None`, `neighbours(lon: float, lat: float, *, exclude: str | None = None) -> list[tuple[str, float]]`, `any_within(lon, lat, *, exclude=None, accept=None) -> str | None`, `__len__`, `__contains__`.

The 2 km separation cap (Task 8) and the 10 km split buffer (Task 11) both need "is any already-placed point within R of this one", with insertion and removal interleaved. Bucketing is a *superset* filter; every returned distance is an exact haversine, so the decision never depends on the bucketing.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_proximity.py`:

```python
"""Radius queries used by the 2 km separation cap and the 10 km split buffer.

    python -m pytest data/aerial/tests/test_corpus_proximity.py -v
"""
from __future__ import annotations

import math

import pytest

from data.aerial.corpus.proximity import SpatialIndex, haversine_m


def test_haversine_matches_a_known_distance():
    # One degree of latitude on the WorldCover sphere.
    d = haversine_m(15.0, 46.0, 15.0, 47.0)
    assert d == pytest.approx(math.pi * 6_371_007.181 / 180.0, rel=1e-9)


def test_haversine_is_symmetric_and_zero_on_itself():
    assert haversine_m(15.0, 46.0, 15.0, 46.0) == pytest.approx(0.0, abs=1e-9)
    assert haversine_m(15.0, 46.0, 15.1, 46.1) == pytest.approx(
        haversine_m(15.1, 46.1, 15.0, 46.0), rel=1e-12)


def test_point_just_inside_the_radius_is_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    dlat = 1_900.0 / (math.pi * 6_371_007.181 / 180.0)
    assert idx.any_within(15.0, 46.0 + dlat) == "a"


def test_point_just_outside_the_radius_is_not_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    dlat = 2_100.0 / (math.pi * 6_371_007.181 / 180.0)
    assert idx.any_within(15.0, 46.0 + dlat) is None


def test_east_west_neighbours_are_found_at_high_latitude():
    """Longitude degrees shrink with latitude; a fixed-degree bucket grid
    would miss these."""
    idx = SpatialIndex(2_000.0)
    idx.add("a", 20.0, 70.0)
    dlon = 1_500.0 / (math.pi * 6_371_007.181 / 180.0 * math.cos(math.radians(70.0)))
    assert idx.any_within(20.0 + dlon, 70.0) == "a"


def test_antimeridian_neighbours_are_found():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 179.995, -45.0)
    assert idx.any_within(-179.995, -45.0) == "a"


def test_removed_points_are_gone():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    idx.remove("a")
    assert idx.any_within(15.0, 46.0) is None
    assert len(idx) == 0
    assert "a" not in idx


def test_exclude_ignores_the_named_key():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0, exclude="a") is None


def test_accept_predicate_filters_hits():
    idx = SpatialIndex(10_000.0)
    idx.add("train_1", 15.0, 46.0)
    assert idx.any_within(15.0, 46.0, accept=lambda k: k.startswith("val")) is None
    assert idx.any_within(15.0, 46.0, accept=lambda k: k.startswith("train")) == "train_1"


def test_neighbours_returns_exact_distances_sorted():
    idx = SpatialIndex(10_000.0)
    deg = math.pi * 6_371_007.181 / 180.0
    idx.add("far", 15.0, 46.0 + 8_000.0 / deg)
    idx.add("near", 15.0, 46.0 + 3_000.0 / deg)
    hits = idx.neighbours(15.0, 46.0)
    assert [k for k, _ in hits] == ["near", "far"]
    assert hits[0][1] == pytest.approx(3_000.0, rel=1e-3)


def test_adding_a_duplicate_key_is_refused():
    idx = SpatialIndex(2_000.0)
    idx.add("a", 15.0, 46.0)
    with pytest.raises(ValueError, match="already indexed"):
        idx.add("a", 16.0, 46.0)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_proximity.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.proximity'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/proximity.py`:

```python
"""Incremental radius queries over lon/lat points.

Two rules in this package are proximity rules: the 2 km minimum separation
between selected crop centres (design §7.2) and the 10 km buffer between
splits (parent §10). Both need insertion, removal and "is anything within R"
interleaved, so a static KD-tree does not fit.

Bucketing is only ever a SUPERSET filter: candidate keys come from a
latitude-band grid whose longitude step widens with 1/cos(lat), and every
returned distance is an exact haversine. A bucketing bug can therefore cost
performance, never correctness of a decision.
"""
from __future__ import annotations

import math
from typing import Callable, Iterable

# WorldCover, and hence every proportion computed against it, is on a sphere
# of this radius. Using the same constant everywhere keeps the 2 km and 10 km
# thresholds consistent with the land-cover areas.
EARTH_RADIUS_M = 6_371_007.181
_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0
_MIN_COS = 1e-6


def haversine_m(lon_a: float, lat_a: float, lon_b: float, lat_b: float) -> float:
    phi_a, phi_b = math.radians(lat_a), math.radians(lat_b)
    dphi = phi_b - phi_a
    dlam = math.radians(lon_b - lon_a)
    h = (math.sin(dphi / 2.0) ** 2
         + math.cos(phi_a) * math.cos(phi_b) * math.sin(dlam / 2.0) ** 2)
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


class SpatialIndex:
    """Points bucketed into latitude bands of `radius_m`, each band split into
    longitude cells wide enough to be at least `radius_m` on the ground at
    that band's poleward edge."""

    def __init__(self, radius_m: float) -> None:
        if radius_m <= 0:
            raise ValueError("radius_m must be positive")
        self.radius_m = float(radius_m)
        self._dlat = self.radius_m / _M_PER_DEG
        self._buckets: dict[tuple[int, int], list[str]] = {}
        self._points: dict[str, tuple[float, float]] = {}
        self._where: dict[str, tuple[int, int]] = {}

    # -- bucket geometry -------------------------------------------------
    def _band(self, lat: float) -> int:
        return math.floor(lat / self._dlat)

    def _dlon(self, band: int) -> float:
        """Longitude width of this band's cells. Uses the band edge nearer the
        pole, where a degree of longitude is shortest, so the cell is never
        narrower than `radius_m` anywhere inside the band."""
        lo, hi = band * self._dlat, (band + 1) * self._dlat
        worst = max(abs(lo), abs(hi))
        cos = max(math.cos(math.radians(min(worst, 90.0))), _MIN_COS)
        return min(360.0, self._dlat / cos)

    def _cell(self, band: int, lon: float) -> int:
        dlon = self._dlon(band)
        if dlon >= 360.0:
            return 0
        return math.floor(((lon + 180.0) % 360.0) / dlon)

    def _cells_to_scan(self, lon: float, lat: float) -> Iterable[tuple[int, int]]:
        band0 = self._band(lat)
        for band in (band0 - 1, band0, band0 + 1):
            dlon = self._dlon(band)
            if dlon >= 360.0:
                yield (band, 0)
                continue
            n = max(1, int(math.ceil(360.0 / dlon)))
            base = self._cell(band, lon)
            for offset in (-1, 0, 1):
                yield (band, (base + offset) % n)

    # -- mutation --------------------------------------------------------
    def add(self, key: str, lon: float, lat: float) -> None:
        if key in self._points:
            raise ValueError(f"{key!r} is already indexed")
        band = self._band(lat)
        bucket = (band, self._cell(band, lon))
        self._buckets.setdefault(bucket, []).append(key)
        self._points[key] = (lon, lat)
        self._where[key] = bucket

    def remove(self, key: str) -> None:
        bucket = self._where.pop(key, None)
        if bucket is None:
            raise KeyError(key)
        self._buckets[bucket].remove(key)
        if not self._buckets[bucket]:
            del self._buckets[bucket]
        del self._points[key]

    def __len__(self) -> int:
        return len(self._points)

    def __contains__(self, key: str) -> bool:
        return key in self._points

    # -- query -----------------------------------------------------------
    def neighbours(self, lon: float, lat: float, *, exclude: str | None = None,
                   accept: Callable[[str], bool] | None = None
                   ) -> list[tuple[str, float]]:
        seen: set[str] = set()
        hits: list[tuple[str, float]] = []
        for bucket in self._cells_to_scan(lon, lat):
            for key in self._buckets.get(bucket, ()):
                if key in seen or key == exclude:
                    continue
                seen.add(key)
                if accept is not None and not accept(key):
                    continue
                plon, plat = self._points[key]
                d = haversine_m(lon, lat, plon, plat)
                if d <= self.radius_m:
                    hits.append((key, d))
        hits.sort(key=lambda kv: (kv[1], kv[0]))
        return hits

    def any_within(self, lon: float, lat: float, *, exclude: str | None = None,
                   accept: Callable[[str], bool] | None = None) -> str | None:
        hits = self.neighbours(lon, lat, exclude=exclude, accept=accept)
        return hits[0][0] if hits else None
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_proximity.py -v`
Expected: PASS, 11 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `429 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/proximity.py data/aerial/tests/test_corpus_proximity.py
git commit -m "corpus: incremental lon/lat radius index for the separation and buffer rules

Bucketing is a superset filter only - latitude bands with a 1/cos(lat)
longitude step, and an exact haversine on every hit - so the 2 km cap and
the 10 km split buffer can never be decided by a bucketing artefact."
```

---

## Task 3: `label_cover.py` — WorldCover proportions and transition entropy

**Files:**
- Create: `data/aerial/corpus/label_cover.py`
- Test: `data/aerial/tests/test_corpus_label_cover.py`

**Interfaces:**
- Consumes: `data.aerial.corpus.proximity.EARTH_RADIUS_M`, `data.aerial.tests.corpus_factory.make_candidate` (tests only).
- Produces: `WORLDCOVER_CLASSES: dict[int, str]`, `WORLDCOVER_VERSIONS: dict[str, tuple[str, str]]`, `TRANSITION_ENTROPY_BITS: float`, `MIN_COVERED_FRACTION: float`, `worldcover_tile_name(lon, lat) -> str`, `worldcover_key(lon, lat, version) -> str`, `worldcover_keys_for_bbox(lonlat_bbox, version) -> tuple[str, ...]`, `shannon_entropy_bits(proportions) -> float`, `cover_label(crop_id, codes, transform, *, crop_crs, crop_bbox, version, keys) -> CoverLabel`, `class CoverLabel` with `proportion(name) -> float` and `group_proportion(names) -> float`, `read_cover_window(...)` (live path, injected reader).

ESA WorldCover is 10 m, CC-BY-4.0, `s3://esa-worldcover`, anonymous — verified HTTP 206 on a ranged GET, and re-verified by listing on 2026-07-30: keys are `v200/2021/map/ESA_WorldCover_10m_2021_v200_N00E006_Map.tif`, 3° × 3° tiles named by their SW corner. The registry already carries it as a `stratification_source` with licence `esa_worldcover_ccby40@2026-07-29` and versions `["v100-2020", "v200-2021"]`.

Proportions are **measured by area**, not by pixel count: WorldCover cells are 1/12000° square, so their ground area shrinks as cos(lat). Cell centres are transformed into the crop's own projected CRS and tested against the crop bbox, which is exact — reprojecting the crop bbox to lon/lat and taking its envelope would over-count by the meridian-convergence rotation.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_label_cover.py`:

```python
"""ESA WorldCover land-cover proportions and the transition entropy that
parent §7's >=30% quota is computed from. Measured, never inferred.

No test here touches the network: every raster is synthesised in memory.

    python -m pytest data/aerial/tests/test_corpus_label_cover.py -v
"""
from __future__ import annotations

import math

import numpy as np
import pytest
from rasterio.transform import from_origin

from data.aerial.corpus.label_cover import (
    MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS, WORLDCOVER_CLASSES,
    CoverLabel, cover_label, shannon_entropy_bits, worldcover_key,
    worldcover_keys_for_bbox, worldcover_tile_name,
)

DEG = 1.0 / 12000.0
# A 240 x 240 window at (15.0 E, 46.02 N) spans lon 15.0-15.02, lat 46.0-46.02.
# CROP sits comfortably inside it, so every cell the crop needs exists.
CROP = (15.004, 46.004, 15.016, 46.016)


def _window(codes_2d: np.ndarray, west: float = 15.0, north: float = 46.02):
    """A WorldCover-shaped window: EPSG:4326, 1/12000 degree cells."""
    return codes_2d.astype(np.uint8), from_origin(west, north, DEG, DEG)


def _uniform_window(code: int, *, n: int = 240):
    return _window(np.full((n, n), code, dtype=np.uint8))


# -- tile naming ---------------------------------------------------------
def test_tile_name_uses_the_south_west_corner_on_a_three_degree_grid():
    assert worldcover_tile_name(16.4, 46.1) == "N45E015"


def test_tile_name_in_the_southern_and_western_hemispheres():
    assert worldcover_tile_name(-60.5, -0.5) == "S03W063"


def test_key_matches_the_published_layout():
    assert worldcover_key(6.5, 0.5, "v200-2021") == (
        "v200/2021/map/ESA_WorldCover_10m_2021_v200_N00E006_Map.tif")


def test_v100_key_uses_the_2020_year():
    assert worldcover_key(15.5, 46.5, "v100-2020") == (
        "v100/2020/map/ESA_WorldCover_10m_2020_v100_N45E015_Map.tif")


def test_unknown_version_is_refused():
    with pytest.raises(ValueError, match="unknown WorldCover version"):
        worldcover_key(15.5, 46.5, "v300-2099")


def test_a_bbox_straddling_a_tile_boundary_needs_both_tiles():
    keys = worldcover_keys_for_bbox((14.99, 46.0, 15.01, 46.02), "v200-2021")
    assert len(keys) == 2
    assert any("N45E012" in k for k in keys)
    assert any("N45E015" in k for k in keys)


# -- entropy -------------------------------------------------------------
def test_single_class_has_zero_entropy():
    assert shannon_entropy_bits({"tree_cover": 1.0}) == pytest.approx(0.0)


def test_balanced_two_class_is_exactly_one_bit():
    assert shannon_entropy_bits(
        {"tree_cover": 0.5, "cropland": 0.5}) == pytest.approx(1.0)


def test_ninety_ten_is_below_the_transition_threshold():
    h = shannon_entropy_bits({"tree_cover": 0.9, "cropland": 0.1})
    assert h == pytest.approx(0.4689955935, rel=1e-9)
    assert h < TRANSITION_ENTROPY_BITS


def test_zero_proportions_do_not_contribute():
    assert shannon_entropy_bits(
        {"tree_cover": 0.5, "cropland": 0.5, "built_up": 0.0}
    ) == pytest.approx(1.0)


# -- proportions ---------------------------------------------------------
def test_uniform_forest_crop_is_all_tree_cover():
    codes, transform = _uniform_window(10)
    label = cover_label("crop_a", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(1.0)
    assert label.entropy_bits == pytest.approx(0.0)
    assert label.is_transition is False
    assert label.usable is True
    assert label.covered_fraction == pytest.approx(1.0, abs=1e-6)


def test_half_and_half_crop_is_a_transition():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, n // 2:] = 40
    codes, transform = _window(arr)
    label = cover_label("crop_b", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(0.5, abs=0.005)
    assert label.proportion("cropland") == pytest.approx(0.5, abs=0.005)
    assert label.entropy_bits == pytest.approx(1.0, abs=0.001)
    assert label.is_transition is True


def test_proportions_sum_to_one_and_are_sorted():
    n = 240
    arr = np.full((n, n), 50, dtype=np.uint8)
    arr[:40] = 10
    arr[40:60] = 80
    codes, transform = _window(arr)
    label = cover_label("crop_c", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert sum(p for _, p in label.proportions) == pytest.approx(1.0)
    assert [name for name, _ in label.proportions] == sorted(
        name for name, _ in label.proportions)
    assert label.proportion("permanent_water") == pytest.approx(0.0833, abs=0.005)


def test_group_proportion_sums_named_classes():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, n // 2:] = 20
    codes, transform = _window(arr)
    label = cover_label("crop_d", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.group_proportion(("tree_cover", "shrubland")) == pytest.approx(1.0)
    assert label.group_proportion(("built_up",)) == pytest.approx(0.0)


def test_a_window_that_does_not_cover_the_crop_is_unusable():
    """A crop whose WorldCover tile is missing must not be silently labelled
    from the fragment that happens to exist."""
    codes, transform = _uniform_window(10, n=20)
    label = cover_label("crop_e", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.usable is False
    assert label.covered_fraction < MIN_COVERED_FRACTION


def test_unmapped_class_codes_are_excluded_from_the_covered_area():
    n = 240
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:120] = 0  # WorldCover no-data over the northern half of the crop
    codes, transform = _window(arr)
    label = cover_label("crop_f", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert label.covered_fraction == pytest.approx(0.5, abs=0.01)
    assert label.usable is False
    assert label.proportion("tree_cover") == pytest.approx(1.0)


def test_a_projected_crop_selects_only_the_cells_inside_its_own_square():
    """The crop is a 1024 m square in EPSG:32633. Cells outside it must not
    count even though they sit inside the window, which is why membership is
    tested by transforming cell centres into the crop's CRS."""
    n = 400
    arr = np.full((n, n), 10, dtype=np.uint8)
    arr[:, 300:] = 40  # cropland east of lon 15.005, outside the crop
    codes, transform = _window(arr, west=14.98, north=46.07)
    label = cover_label("crop_g", codes, transform, crop_crs="EPSG:32633",
                        crop_bbox=(499_000.0, 5_100_000.0, 500_024.0, 5_101_024.0),
                        version="v200-2021", keys=("k",))
    assert label.proportion("tree_cover") == pytest.approx(1.0)
    assert label.proportion("cropland") == pytest.approx(0.0)
    assert label.covered_fraction == pytest.approx(0.994, abs=0.01)
    assert label.usable is True


def test_every_class_code_has_a_name():
    assert set(WORLDCOVER_CLASSES) == {10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100}
    assert len(set(WORLDCOVER_CLASSES.values())) == 11


def test_cover_label_is_frozen():
    codes, transform = _uniform_window(10)
    label = cover_label("crop_h", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=CROP, version="v200-2021", keys=("k",))
    assert isinstance(label, CoverLabel)
    with pytest.raises(Exception):
        label.entropy_bits = 3.0
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_label_cover.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.label_cover'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/label_cover.py`:

```python
"""ESA WorldCover land-cover proportions per crop, and the transition entropy
parent §7's >=30% quota is computed from (design D5).

WorldCover is 10 m, CC-BY-4.0, anonymous on `s3://esa-worldcover`, and is
already declared in the registry as a stratification source
(`esa_worldcover_ccby40@2026-07-29`, versions v100-2020 and v200-2021).
Key layout re-verified by bucket listing 2026-07-30:

    v200/2021/map/ESA_WorldCover_10m_2021_v200_N00E006_Map.tif

3 degree x 3 degree tiles named by their SOUTH-WEST corner.

This is the MEASURED half of design D5's two-source rule: RemoteCLIP proposes
a scene family, and these proportions are what may veto it.

Proportions are areas, not pixel counts. A WorldCover cell is 1/12000 degree
square, so its ground area is proportional to cos(lat); at 70 N a cell is 34%
of the area of one at the equator. Counting pixels would bias every
proportion in mountainous northern crops.

The crop is a square in ITS OWN projected CRS. Cell centres are transformed
into that CRS and tested against the crop bbox. Reprojecting the crop bbox to
lon/lat and taking the envelope instead would include a wedge of ground
outside the crop wherever the grid is rotated against the meridian.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

import numpy as np
from affine import Affine
from rasterio.warp import transform as warp_transform

from data.aerial.corpus.proximity import EARTH_RADIUS_M

WORLDCOVER_CLASSES: dict[int, str] = {
    10: "tree_cover",
    20: "shrubland",
    30: "grassland",
    40: "cropland",
    50: "built_up",
    60: "bare_sparse_vegetation",
    70: "snow_and_ice",
    80: "permanent_water",
    90: "herbaceous_wetland",
    95: "mangroves",
    100: "moss_and_lichen",
}

# (version directory, year) for each version the registry declares.
WORLDCOVER_VERSIONS: dict[str, tuple[str, str]] = {
    "v100-2020": ("v100", "2020"),
    "v200-2021": ("v200", "2021"),
}
DEFAULT_WORLDCOVER_VERSION = "v200-2021"
WORLDCOVER_BUCKET = "esa-worldcover"
WORLDCOVER_REGION = "eu-central-1"
WORLDCOVER_LICENCE_REF = "esa_worldcover_ccby40@2026-07-29"

WORLDCOVER_DEG_PER_PIXEL = 1.0 / 12000.0
TILE_DEG = 3.0

# Design S4: 1.0 bit is exactly a balanced two-class crop. A single-class crop
# scores 0; a 90/10 crop scores 0.469. Recorded in the dataset card as the
# operationalised threshold behind parent §7's transition quota.
TRANSITION_ENTROPY_BITS = 1.0

# A crop whose WorldCover window is incomplete (missing tile, no-data) must not
# be labelled from the fragment that happens to exist.
MIN_COVERED_FRACTION = 0.95

_M_PER_DEG = math.pi * EARTH_RADIUS_M / 180.0
_CELL_NS_M = _M_PER_DEG * WORLDCOVER_DEG_PER_PIXEL


def worldcover_tile_name(lon: float, lat: float) -> str:
    lat_sw = int(math.floor(lat / TILE_DEG) * TILE_DEG)
    lon_sw = int(math.floor(lon / TILE_DEG) * TILE_DEG)
    ns = "N" if lat_sw >= 0 else "S"
    ew = "E" if lon_sw >= 0 else "W"
    return f"{ns}{abs(lat_sw):02d}{ew}{abs(lon_sw):03d}"


def worldcover_key(lon: float, lat: float,
                   version: str = DEFAULT_WORLDCOVER_VERSION) -> str:
    if version not in WORLDCOVER_VERSIONS:
        raise ValueError(f"unknown WorldCover version {version!r}; "
                         f"registry declares {sorted(WORLDCOVER_VERSIONS)}")
    ver, year = WORLDCOVER_VERSIONS[version]
    tile = worldcover_tile_name(lon, lat)
    return f"{ver}/{year}/map/ESA_WorldCover_10m_{year}_{ver}_{tile}_Map.tif"


def worldcover_keys_for_bbox(lonlat_bbox: tuple[float, float, float, float],
                             version: str = DEFAULT_WORLDCOVER_VERSION
                             ) -> tuple[str, ...]:
    """Every tile a crop's lon/lat envelope touches. A crop on a 3 degree
    boundary needs two tiles, or four at a corner."""
    west, south, east, north = lonlat_bbox
    keys: list[str] = []
    lat = math.floor(south / TILE_DEG) * TILE_DEG
    while lat <= north:
        lon = math.floor(west / TILE_DEG) * TILE_DEG
        while lon <= east:
            key = worldcover_key(lon + 0.5, lat + 0.5, version)
            if key not in keys:
                keys.append(key)
            lon += TILE_DEG
        lat += TILE_DEG
    return tuple(keys)


def shannon_entropy_bits(proportions: Mapping[str, float]) -> float:
    h = 0.0
    for p in proportions.values():
        if p > 0.0:
            h -= p * math.log2(p)
    return h


@dataclass(frozen=True)
class CoverLabel:
    crop_id: str
    proportions: tuple[tuple[str, float], ...]
    entropy_bits: float
    is_transition: bool
    covered_fraction: float
    worldcover_version: str
    worldcover_keys: tuple[str, ...]
    usable: bool

    def proportion(self, name: str) -> float:
        for key, value in self.proportions:
            if key == name:
                return value
        return 0.0

    def group_proportion(self, names: Sequence[str]) -> float:
        return sum(self.proportion(n) for n in names)

    def as_dict(self) -> dict[str, float]:
        return {k: v for k, v in self.proportions}


def cover_label(crop_id: str, codes: np.ndarray, transform: Affine, *,
                crop_crs: str, crop_bbox: tuple[float, float, float, float],
                version: str = DEFAULT_WORLDCOVER_VERSION,
                keys: Sequence[str] = ()) -> CoverLabel:
    """Area-weighted class proportions of `crop_bbox` (in `crop_crs`) read off
    a WorldCover window `codes` whose geotransform is `transform` in
    EPSG:4326."""
    if codes.ndim != 2:
        raise ValueError(f"codes must be 2-D, got {codes.shape}")
    rows, cols = codes.shape
    col_idx = np.arange(cols) + 0.5
    row_idx = np.arange(rows) + 0.5
    lons = transform.c + transform.a * col_idx
    lats = transform.f + transform.e * row_idx
    lon_grid, lat_grid = np.meshgrid(lons, lats)

    if crop_crs.upper() in ("EPSG:4326", "OGC:CRS84"):
        xs = lon_grid.ravel()
        ys = lat_grid.ravel()
    else:
        xs_l, ys_l = warp_transform("EPSG:4326", crop_crs,
                                    lon_grid.ravel().tolist(),
                                    lat_grid.ravel().tolist())
        xs = np.asarray(xs_l)
        ys = np.asarray(ys_l)

    west, south, east, north = crop_bbox
    inside = ((xs >= west) & (xs < east) & (ys >= south) & (ys < north))
    inside = inside.reshape(codes.shape)

    # Cell ground area varies as cos(lat); a cell is 9.26 m north-south.
    cell_area = (_CELL_NS_M ** 2) * np.cos(np.radians(lat_grid))
    crop_area = _crop_area_m2(crop_bbox, crop_crs)

    counted: dict[str, float] = {}
    covered_area = 0.0
    for code, name in WORLDCOVER_CLASSES.items():
        mask = inside & (codes == code)
        if not mask.any():
            continue
        area = float(cell_area[mask].sum())
        counted[name] = area
        covered_area += area

    if covered_area > 0.0:
        proportions = {k: v / covered_area for k, v in counted.items()}
    else:
        proportions = {}
    entropy = shannon_entropy_bits(proportions)
    covered_fraction = covered_area / crop_area if crop_area > 0 else 0.0
    usable = covered_fraction >= MIN_COVERED_FRACTION
    return CoverLabel(
        crop_id=crop_id,
        proportions=tuple(sorted(proportions.items())),
        entropy_bits=entropy,
        is_transition=entropy >= TRANSITION_ENTROPY_BITS,
        covered_fraction=covered_fraction,
        worldcover_version=version,
        worldcover_keys=tuple(keys),
        usable=usable,
    )


def _crop_area_m2(bbox: tuple[float, float, float, float], crs: str) -> float:
    west, south, east, north = bbox
    if crs.upper() in ("EPSG:4326", "OGC:CRS84"):
        mid_lat = (south + north) / 2.0
        return ((east - west) * _M_PER_DEG * math.cos(math.radians(mid_lat))
                * (north - south) * _M_PER_DEG)
    return (east - west) * (north - south)


def read_cover_window(crop_bbox: tuple[float, float, float, float], crop_crs: str,
                      *, version: str = DEFAULT_WORLDCOVER_VERSION,
                      open_dataset: Callable[[str], object],
                      ) -> tuple[np.ndarray, Affine, tuple[str, ...]]:
    """Live path. `open_dataset(key)` must return an open rasterio dataset for
    the WorldCover object; the caller owns the transport (see
    `python -m data.aerial.corpus.label_cover`). Kept behind an injected
    callable so that no unit test can reach the network.
    """
    import rasterio.windows

    west, south, east, north = crop_bbox
    corners_x = [west, east, east, west]
    corners_y = [south, south, north, north]
    lons, lats = warp_transform(crop_crs, "EPSG:4326", corners_x, corners_y)
    pad = 2 * WORLDCOVER_DEG_PER_PIXEL
    envelope = (min(lons) - pad, min(lats) - pad, max(lons) + pad, max(lats) + pad)
    keys = worldcover_keys_for_bbox(envelope, version)
    if len(keys) != 1:
        raise NotImplementedError(
            f"crop spans {len(keys)} WorldCover tiles {keys}; mosaic the window "
            f"before calling cover_label")
    with open_dataset(keys[0]) as ds:  # type: ignore[union-attr]
        win = rasterio.windows.from_bounds(*envelope, transform=ds.transform)
        win = win.round_offsets().round_lengths()
        codes = ds.read(1, window=win)
        transform = ds.window_transform(win)
    return codes, transform, keys


def _main(argv: Sequence[str] | None = None) -> int:
    """Explicitly-marked integration path: reads one real WorldCover window
    from the anonymous bucket and prints the resulting label.

        python -m data.aerial.corpus.label_cover --lon 15.5 --lat 46.05
    """
    import argparse

    import boto3
    import rasterio
    from botocore import UNSIGNED
    from botocore.config import Config

    parser = argparse.ArgumentParser()
    parser.add_argument("--lon", type=float, required=True)
    parser.add_argument("--lat", type=float, required=True)
    parser.add_argument("--version", default=DEFAULT_WORLDCOVER_VERSION)
    args = parser.parse_args(argv)

    client = boto3.client("s3", region_name=WORLDCOVER_REGION,
                          config=Config(signature_version=UNSIGNED))
    key = worldcover_key(args.lon, args.lat, args.version)
    body = client.get_object(Bucket=WORLDCOVER_BUCKET, Key=key)["Body"].read()
    with rasterio.MemoryFile(body) as mem, mem.open() as ds:
        codes = ds.read(1)
        transform = ds.transform
    half = 512.0 / _M_PER_DEG
    bbox = (args.lon - half, args.lat - half, args.lon + half, args.lat + half)
    label = cover_label("cli", codes, transform, crop_crs="EPSG:4326",
                        crop_bbox=bbox, version=args.version, keys=(key,))
    print(key)
    print(label)
    return 0


if __name__ == "__main__":  # pragma: no cover - integration entry point
    raise SystemExit(_main())
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_label_cover.py -v`
Expected: PASS, 19 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `448 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/label_cover.py data/aerial/tests/test_corpus_label_cover.py
git commit -m "corpus: measured WorldCover proportions and transition entropy

Design D5's measured half. Proportions are areas (cos-lat weighted cells),
not pixel counts, and crop membership is tested by transforming cell centres
into the crop's own CRS rather than enveloping the crop in lon/lat. An
incomplete window yields usable=False rather than a label from the fragment
that happened to exist. Network reads are behind an injected opener."
```

---

## Task 4: the scene-family table — shares, prompts and consistency predicates as data

**Files:**
- Create: `data/aerial/corpus/scene_families.yaml`
- Create: `data/aerial/corpus/label_scene.py` (loader only; Task 5 adds the model path)
- Test: `data/aerial/tests/test_corpus_label_scene.py`

**Interfaces:**
- Consumes: `data.aerial.corpus.label_cover.WORLDCOVER_CLASSES`.
- Produces: `class Predicate(group: str, min: float | None, max: float | None)`, `class FamilySpec(id: str, share: Fraction, prompts: tuple[str, ...], requires: tuple[Predicate, ...])`, `class FamilyTable` with `version: str`, `min_top1_posterior: float`, `min_top1_top2_margin: float`, `secondary_min_posterior: float`, `groups: Mapping[str, tuple[str, ...]]`, `families: tuple[FamilySpec, ...]`, `family_ids -> tuple[str, ...]`, `shares -> dict[str, Fraction]`, `spec(family_id) -> FamilySpec`; `DEFAULT_FAMILY_TABLE: Path`; `load_family_table(path=DEFAULT_FAMILY_TABLE) -> FamilyTable`.

Design D5 requires the consistency predicates to be **data in one table**, auditable and changeable without touching code. The same table carries the parent §7 family shares (so the allocator and the labeller can never disagree about the family set) and the RemoteCLIP prompt bank.

The predicates are deliberately **necessary, not sufficient** conditions. WorldCover cannot distinguish an industrial estate from a dense residential one — both are `built_up` — so `industrial` requires built-up presence and nothing more. The predicate's job is to veto a *contradiction* (RemoteCLIP says dense urban over a crop that is 95% forest), not to reproduce the classifier.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_label_scene.py`:

```python
"""The scene-family table and the two-source agreement rule (design D5).

Parent §7: RemoteCLIP is NOT ground truth. Its argmax becomes the primary
family only where ESA WorldCover's measured proportions do not contradict it.

No test here touches the network or loads a model: posteriors and embeddings
are synthesised.

    python -m pytest data/aerial/tests/test_corpus_label_scene.py -v
"""
from __future__ import annotations

from fractions import Fraction

import pytest
import yaml

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES
from data.aerial.corpus.label_scene import (
    DEFAULT_FAMILY_TABLE, load_family_table,
)

EXPECTED_FAMILIES = (
    "agriculture", "forest", "rural_village", "suburban", "dense_urban",
    "industrial", "transport", "water", "mountain", "construction",
)


def test_the_table_declares_the_ten_parent_families_in_share_order():
    table = load_family_table()
    assert table.family_ids == EXPECTED_FAMILIES


def test_shares_match_parent_section_7_exactly():
    table = load_family_table()
    assert table.shares["agriculture"] == Fraction("0.22")
    assert table.shares["forest"] == Fraction("0.18")
    assert table.shares["rural_village"] == Fraction("0.15")
    assert table.shares["suburban"] == Fraction("0.12")
    assert table.shares["dense_urban"] == Fraction("0.08")
    assert table.shares["industrial"] == Fraction("0.07")
    assert table.shares["transport"] == Fraction("0.05")
    assert table.shares["water"] == Fraction("0.05")
    assert table.shares["mountain"] == Fraction("0.04")
    assert table.shares["construction"] == Fraction("0.04")
    assert sum(table.shares.values()) == Fraction(1)


def test_every_family_has_prompts_and_at_least_one_predicate():
    table = load_family_table()
    for spec in table.families:
        assert len(spec.prompts) >= 3, spec.id
        assert len(spec.requires) >= 1, spec.id


def test_every_group_member_is_a_real_worldcover_class():
    table = load_family_table()
    names = set(WORLDCOVER_CLASSES.values())
    for group, members in table.groups.items():
        assert set(members) <= names, group


def test_thresholds_are_present():
    table = load_family_table()
    assert 0.0 < table.min_top1_posterior < 1.0
    assert 0.0 <= table.min_top1_top2_margin < 1.0
    assert 0.0 < table.secondary_min_posterior < 1.0


def test_dense_urban_requires_a_built_up_majority():
    table = load_family_table()
    preds = {p.group: p for p in table.spec("dense_urban").requires}
    assert preds["built"].min == 0.50


def test_shares_that_do_not_sum_to_one_are_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    raw["families"][0]["share"] = "0.99"
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="shares must sum to exactly 1"):
        load_family_table(bad)


def test_a_predicate_naming_an_unknown_group_is_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    raw["families"][0]["requires"] = [{"group": "nonesuch", "min": 0.5}]
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="unknown group 'nonesuch'"):
        load_family_table(bad)


def test_a_group_naming_an_unknown_cover_class_is_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    raw["groups"]["built"] = ["concrete"]
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="not a WorldCover class"):
        load_family_table(bad)


def test_a_family_with_no_prompts_is_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    raw["families"][0]["prompts"] = []
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="at least one prompt"):
        load_family_table(bad)


def test_a_predicate_with_min_above_max_is_refused(tmp_path):
    raw = yaml.safe_load(DEFAULT_FAMILY_TABLE.read_text())
    raw["families"][0]["requires"] = [{"group": "built", "min": 0.8, "max": 0.2}]
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="min 0.8 exceeds max 0.2"):
        load_family_table(bad)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_label_scene.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.label_scene'`.

- [ ] **Step 3: Write the table**

Create `data/aerial/corpus/scene_families.yaml`:

```yaml
# The one auditable table behind design D5's two-source agreement rule.
#
# Parent §7 states plainly that RemoteCLIP is NOT ground truth. This file holds
# everything a reviewer needs to check that claim without reading code: the ten
# families and their shares (parent §7), the prompt bank RemoteCLIP is scored
# against, and the ESA WorldCover predicates that may VETO its argmax.
#
# The predicates are NECESSARY conditions, not sufficient ones. WorldCover has
# one built-up class, so it cannot tell an industrial estate from a housing
# estate; `industrial` therefore requires built-up presence and no more. A
# predicate exists to catch a contradiction (dense urban over 95% forest), not
# to re-derive the classifier.
#
# `share` is written as a STRING so that Fraction() parses it exactly; a YAML
# float 0.22 is not 22/100 and the quota table must sum to exactly 50,000.
version: scene_families_v1

thresholds:
  # RemoteCLIP's own confidence must clear these before its argmax is trusted.
  min_top1_posterior: 0.20
  min_top1_top2_margin: 0.05
  # Secondary labels are kept even for disputed crops (design D5).
  secondary_min_posterior: 0.10

groups:
  built: [built_up]
  woody: [tree_cover, shrubland]
  herbaceous: [grassland, cropland]
  cultivated: [cropland]
  vegetated: [tree_cover, shrubland, grassland, cropland]
  water: [permanent_water, herbaceous_wetland, mangroves]
  barren: [bare_sparse_vegetation, snow_and_ice, moss_and_lichen]

families:
  - id: agriculture
    share: "0.22"
    prompts:
      - "an aerial photograph of cultivated farmland and crop fields"
      - "an aerial view of open pasture and grazing meadows"
      - "a top-down photograph of arable field parcels"
    requires:
      - {group: herbaceous, min: 0.50}
      - {group: built, max: 0.20}

  - id: forest
    share: "0.18"
    prompts:
      - "an aerial photograph of dense forest canopy"
      - "an aerial view of woodland and scrub"
      - "a top-down photograph of trees covering the ground"
    requires:
      - {group: woody, min: 0.50}
      - {group: built, max: 0.15}

  - id: rural_village
    share: "0.15"
    prompts:
      - "an aerial photograph of a small village among farmland"
      - "an aerial view of scattered rural houses and fields"
      - "a top-down photograph of a hamlet with surrounding agriculture"
    requires:
      - {group: built, min: 0.05, max: 0.35}
      - {group: vegetated, min: 0.40}

  - id: suburban
    share: "0.12"
    prompts:
      - "an aerial photograph of low-density residential housing with gardens"
      - "an aerial view of a suburban neighbourhood of detached houses"
      - "a top-down photograph of residential streets and back yards"
    requires:
      - {group: built, min: 0.25, max: 0.60}

  - id: dense_urban
    share: "0.08"
    prompts:
      - "an aerial photograph of a dense city centre with large buildings"
      - "an aerial view of tightly packed urban blocks"
      - "a top-down photograph of a built-up downtown district"
    requires:
      - {group: built, min: 0.50}

  - id: industrial
    share: "0.07"
    prompts:
      - "an aerial photograph of industrial warehouses and factory roofs"
      - "an aerial view of a logistics depot with lorry parking"
      - "a top-down photograph of a commercial industrial estate"
    requires:
      - {group: built, min: 0.35}

  - id: transport
    share: "0.05"
    prompts:
      - "an aerial photograph of a motorway junction"
      - "an aerial view of railway tracks and a rail yard"
      - "a top-down photograph of an airport runway and taxiways"
    requires:
      - {group: built, min: 0.10}

  - id: water
    share: "0.05"
    prompts:
      - "an aerial photograph of a river running through the landscape"
      - "an aerial view of a lake shoreline"
      - "a top-down photograph of coastal water and wetland"
    requires:
      - {group: water, min: 0.15}

  - id: mountain
    share: "0.04"
    prompts:
      - "an aerial photograph of bare rock and mountain ridges"
      - "an aerial view of alpine terrain above the treeline"
      - "a top-down photograph of a karst plateau with exposed limestone"
    requires:
      - {group: barren, min: 0.25}

  - id: construction
    share: "0.04"
    prompts:
      - "an aerial photograph of a construction site with bare earth"
      - "an aerial view of a quarry or open-pit mine"
      - "a top-down photograph of ground cleared for building work"
    requires:
      - {group: built, min: 0.10}
      - {group: barren, min: 0.10}
```

- [ ] **Step 4: Write the loader**

Create `data/aerial/corpus/label_scene.py`:

```python
"""Scene family per crop, from two independent sources that must agree
(design D5, parent §7).

Parent §7 is explicit that RemoteCLIP is not ground truth. The rule this
module implements is therefore:

    primary family = RemoteCLIP argmax, IF ESA WorldCover's measured
    proportions do not contradict it; otherwise `family_disputed`.

A disputed crop keeps its secondary labels and stays in the pool as a
non-quota extra; it is simply not counted towards any quota cell.

Everything a reviewer needs to audit that rule - the families, their parent
§7 shares, the prompt bank and the WorldCover predicates - is data, in
`scene_families.yaml`, not code.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Mapping, Sequence

import yaml

from data.aerial.corpus.label_cover import WORLDCOVER_CLASSES

DEFAULT_FAMILY_TABLE = Path(__file__).with_name("scene_families.yaml")


@dataclass(frozen=True)
class Predicate:
    group: str
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class FamilySpec:
    id: str
    share: Fraction
    prompts: tuple[str, ...]
    requires: tuple[Predicate, ...]


@dataclass(frozen=True)
class FamilyTable:
    version: str
    min_top1_posterior: float
    min_top1_top2_margin: float
    secondary_min_posterior: float
    groups: Mapping[str, tuple[str, ...]]
    families: tuple[FamilySpec, ...]

    @property
    def family_ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.families)

    @property
    def shares(self) -> dict[str, Fraction]:
        return {f.id: f.share for f in self.families}

    def spec(self, family_id: str) -> FamilySpec:
        for f in self.families:
            if f.id == family_id:
                return f
        raise KeyError(family_id)

    def members(self, group: str) -> tuple[str, ...]:
        return self.groups[group]


def load_family_table(path: Path = DEFAULT_FAMILY_TABLE) -> FamilyTable:
    raw = yaml.safe_load(Path(path).read_text())
    version = raw["version"]
    thresholds = raw["thresholds"]

    cover_names = set(WORLDCOVER_CLASSES.values())
    groups: dict[str, tuple[str, ...]] = {}
    for name, members in raw["groups"].items():
        for m in members:
            if m not in cover_names:
                raise ValueError(
                    f"group {name!r} member {m!r} is not a WorldCover class")
        groups[name] = tuple(members)

    families: list[FamilySpec] = []
    seen: set[str] = set()
    for spec in raw["families"]:
        fid = spec["id"]
        if fid in seen:
            raise ValueError(f"duplicate family id {fid!r}")
        seen.add(fid)
        prompts = tuple(spec.get("prompts", ()))
        if not prompts:
            raise ValueError(f"family {fid!r} needs at least one prompt")
        preds: list[Predicate] = []
        for p in spec.get("requires", ()):
            group = p["group"]
            if group not in groups:
                raise ValueError(f"family {fid!r} names unknown group {group!r}")
            lo, hi = p.get("min"), p.get("max")
            for bound in (lo, hi):
                if bound is not None and not (0.0 <= float(bound) <= 1.0):
                    raise ValueError(
                        f"family {fid!r} predicate bound {bound} is outside [0, 1]")
            if lo is not None and hi is not None and float(lo) > float(hi):
                raise ValueError(
                    f"family {fid!r} predicate min {lo} exceeds max {hi}")
            preds.append(Predicate(group=group,
                                   min=None if lo is None else float(lo),
                                   max=None if hi is None else float(hi)))
        if not preds:
            raise ValueError(f"family {fid!r} needs at least one predicate: an "
                             f"unvetoable family would make RemoteCLIP ground truth")
        families.append(FamilySpec(id=fid, share=Fraction(str(spec["share"])),
                                   prompts=prompts, requires=tuple(preds)))

    total = sum(f.share for f in families)
    if total != Fraction(1):
        raise ValueError(f"family shares must sum to exactly 1, got {total}")

    return FamilyTable(
        version=version,
        min_top1_posterior=float(thresholds["min_top1_posterior"]),
        min_top1_top2_margin=float(thresholds["min_top1_top2_margin"]),
        secondary_min_posterior=float(thresholds["secondary_min_posterior"]),
        groups=groups, families=tuple(families))
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `python -m pytest data/aerial/tests/test_corpus_label_scene.py -v`
Expected: PASS, 11 tests.

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `459 passed`.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/corpus/scene_families.yaml data/aerial/corpus/label_scene.py \
        data/aerial/tests/test_corpus_label_scene.py
git commit -m "corpus: scene-family table as auditable data, not code

Design D5 requires the WorldCover consistency predicates to live in one
table so they can be audited and changed without touching code. The same
file carries the parent §7 shares and the RemoteCLIP prompt bank, so the
labeller and the allocator cannot disagree about the family set. A family
with no predicate is refused at load: an unvetoable family would make
RemoteCLIP ground truth, which parent §7 forbids."
```

---

## Task 5: `label_scene.py` — RemoteCLIP posterior and the agreement rule

**Files:**
- Modify: `data/aerial/corpus/label_scene.py` (append)
- Test: `data/aerial/tests/test_corpus_label_scene.py` (append)

**Interfaces:**
- Consumes: `FamilyTable` (Task 4), `CoverLabel` (Task 3).
- Produces: `REMOTECLIP_REPO`, `REMOTECLIP_FILES: dict[str, str]`, `DEFAULT_ARCH`, `model_id(arch) -> str`, `family_posterior(image_emb, text_emb, *, logit_scale=100.0) -> np.ndarray`, `consistency_reasons(spec, cover, table) -> tuple[str, ...]`, `scene_label(crop_id, posterior, cover, table, *, model_id) -> SceneLabel`, `class SceneLabel`, `load_remoteclip(...)`, `text_embeddings(...)`, `image_embeddings(...)`, and the `python -m data.aerial.corpus.label_scene` download entry point.

Verified 2026-07-30 against the HuggingFace API: `chendelong/RemoteCLIP` is ungated and its file list is exactly `RemoteCLIP-RN50.pt`, `RemoteCLIP-ViT-B-32.pt`, `RemoteCLIP-ViT-L-14.pt`.

- [ ] **Step 1: Write the failing test (append to the same module)**

Append to `data/aerial/tests/test_corpus_label_scene.py`:

```python
# --- posterior and agreement -------------------------------------------
import numpy as np

from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import (
    REMOTECLIP_FILES, REMOTECLIP_REPO, SceneLabel, consistency_reasons,
    family_posterior, model_id, scene_label,
)

TABLE = load_family_table()


def _cover(props, *, usable=True, entropy=1.0):
    return CoverLabel(crop_id="c", proportions=tuple(sorted(props.items())),
                      entropy_bits=entropy, is_transition=entropy >= 1.0,
                      covered_fraction=1.0, worldcover_version="v200-2021",
                      worldcover_keys=("k",), usable=usable)


def _posterior(**probs):
    vec = np.zeros(len(TABLE.family_ids), dtype=np.float64)
    for name, p in probs.items():
        vec[TABLE.family_ids.index(name)] = p
    return vec


def test_posterior_peaks_on_the_nearest_prompt_embedding():
    text = np.eye(len(TABLE.family_ids), dtype=np.float64)
    image = text[TABLE.family_ids.index("forest")]
    probs = family_posterior(image, text, logit_scale=10.0)
    assert probs.argmax() == TABLE.family_ids.index("forest")
    assert probs.sum() == pytest.approx(1.0)


def test_posterior_is_flat_for_an_orthogonal_embedding():
    text = np.eye(len(TABLE.family_ids), dtype=np.float64)
    image = np.zeros(len(TABLE.family_ids), dtype=np.float64)
    probs = family_posterior(image, text, logit_scale=10.0)
    assert probs == pytest.approx(np.full(10, 0.1))


def test_agreeing_sources_give_a_primary_family():
    label = scene_label("c1", _posterior(forest=0.7, agriculture=0.2),
                        _cover({"tree_cover": 0.8, "grassland": 0.2}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family == "forest"
    assert label.disputed is False
    assert label.dispute_reason is None
    assert label.secondary_families == ("agriculture",)


def test_worldcover_vetoes_a_contradicted_argmax():
    """RemoteCLIP is confident about dense urban over a crop WorldCover
    measures as 95% tree cover. Parent §7 says RemoteCLIP is not ground
    truth, so the crop is disputed, not urban."""
    label = scene_label("c2", _posterior(dense_urban=0.9, forest=0.05),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.primary_family is None
    assert label.disputed is True
    assert label.dispute_reason.startswith("worldcover_inconsistent:")
    assert "built" in label.dispute_reason


def test_a_disputed_crop_keeps_its_secondary_labels():
    label = scene_label("c3", _posterior(dense_urban=0.6, forest=0.3),
                        _cover({"tree_cover": 0.95, "built_up": 0.05}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert "forest" in label.secondary_families


def test_a_low_confidence_argmax_is_disputed():
    label = scene_label("c4", _posterior(forest=0.15, agriculture=0.14),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_confidence:")


def test_a_narrow_margin_is_disputed():
    label = scene_label("c5", _posterior(forest=0.40, agriculture=0.38),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason.startswith("low_margin:")


def test_an_unusable_cover_label_disputes_the_crop():
    label = scene_label("c6", _posterior(forest=0.9),
                        _cover({"tree_cover": 0.9}, usable=False), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert label.disputed is True
    assert label.dispute_reason == "cover_incomplete"


def test_consistency_reasons_report_the_measured_value():
    reasons = consistency_reasons(TABLE.spec("dense_urban"),
                                  _cover({"tree_cover": 0.95, "built_up": 0.05}),
                                  TABLE)
    assert len(reasons) == 1
    assert "built=0.050" in reasons[0]
    assert "min 0.5" in reasons[0]


def test_a_satisfied_predicate_produces_no_reason():
    assert consistency_reasons(TABLE.spec("dense_urban"),
                               _cover({"built_up": 0.7, "tree_cover": 0.3}),
                               TABLE) == ()


def test_an_upper_bound_predicate_can_veto():
    """agriculture allows at most 20% built-up."""
    reasons = consistency_reasons(TABLE.spec("agriculture"),
                                  _cover({"cropland": 0.5, "built_up": 0.5}),
                                  TABLE)
    assert any("> max 0.2" in r for r in reasons)


def test_scene_label_records_the_model_and_table_version():
    label = scene_label("c7", _posterior(forest=0.8),
                        _cover({"tree_cover": 0.9}), TABLE,
                        model_id=model_id("ViT-B-32"))
    assert isinstance(label, SceneLabel)
    assert label.model_id == "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
    assert label.table_version == "scene_families_v1"


def test_the_checkpoint_names_are_the_ones_the_repository_publishes():
    """Verified against the HuggingFace API 2026-07-30: the repo is ungated
    and holds exactly these three files."""
    assert REMOTECLIP_REPO == "chendelong/RemoteCLIP"
    assert REMOTECLIP_FILES == {
        "RN50": "RemoteCLIP-RN50.pt",
        "ViT-B-32": "RemoteCLIP-ViT-B-32.pt",
        "ViT-L-14": "RemoteCLIP-ViT-L-14.pt",
    }
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_label_scene.py -v`
Expected: FAIL — `ImportError: cannot import name 'family_posterior' from 'data.aerial.corpus.label_scene'`.

- [ ] **Step 3: Implement**

Append to `data/aerial/corpus/label_scene.py`:

```python
# --- RemoteCLIP -------------------------------------------------------------
# Verified 2026-07-30 against https://huggingface.co/api/models/chendelong/RemoteCLIP:
# ungated, and its file list is exactly these three checkpoints.
REMOTECLIP_REPO = "chendelong/RemoteCLIP"
REMOTECLIP_FILES = {
    "RN50": "RemoteCLIP-RN50.pt",
    "ViT-B-32": "RemoteCLIP-ViT-B-32.pt",
    "ViT-L-14": "RemoteCLIP-ViT-L-14.pt",
}
DEFAULT_ARCH = "ViT-B-32"
# CLIP's learned logit scale, exp(t) ~ 100. Zero-shot scoring convention.
DEFAULT_LOGIT_SCALE = 100.0


def model_id(arch: str = DEFAULT_ARCH) -> str:
    if arch not in REMOTECLIP_FILES:
        raise ValueError(f"unknown RemoteCLIP architecture {arch!r}")
    return f"{REMOTECLIP_REPO}:{REMOTECLIP_FILES[arch]}"


@dataclass(frozen=True)
class SceneLabel:
    crop_id: str
    primary_family: str | None
    disputed: bool
    dispute_reason: str | None
    top1_family: str
    top1_posterior: float
    posterior: tuple[tuple[str, float], ...]
    secondary_families: tuple[str, ...]
    model_id: str
    table_version: str


def family_posterior(image_emb, text_emb, *, logit_scale: float = DEFAULT_LOGIT_SCALE):
    """Softmax over cosine similarity between one image embedding and the
    per-family text embeddings, in `table.family_ids` order."""
    import numpy as np

    image = np.asarray(image_emb, dtype=np.float64).reshape(-1)
    text = np.asarray(text_emb, dtype=np.float64)
    if text.ndim != 2 or text.shape[1] != image.shape[0]:
        raise ValueError(f"text_emb {text.shape} does not match image {image.shape}")
    inorm = np.linalg.norm(image)
    tnorm = np.linalg.norm(text, axis=1)
    sims = np.zeros(text.shape[0], dtype=np.float64)
    if inorm > 0:
        safe = tnorm > 0
        sims[safe] = (text[safe] @ image) / (tnorm[safe] * inorm)
    logits = logit_scale * sims
    logits -= logits.max()
    exp = np.exp(logits)
    return exp / exp.sum()


def consistency_reasons(spec: FamilySpec, cover, table: FamilyTable
                        ) -> tuple[str, ...]:
    """Every way `cover` contradicts `spec`. Empty means "not contradicted",
    which is the only thing WorldCover is asked to certify."""
    out: list[str] = []
    for pred in spec.requires:
        value = cover.group_proportion(table.members(pred.group))
        if pred.min is not None and value < pred.min:
            out.append(f"{pred.group}={value:.3f} < min {pred.min}")
        if pred.max is not None and value > pred.max:
            out.append(f"{pred.group}={value:.3f} > max {pred.max}")
    return tuple(out)


def scene_label(crop_id: str, posterior, cover, table: FamilyTable, *,
                model_id: str) -> SceneLabel:
    import numpy as np

    probs = np.asarray(posterior, dtype=np.float64).reshape(-1)
    if probs.shape[0] != len(table.family_ids):
        raise ValueError(
            f"posterior has {probs.shape[0]} entries, table has "
            f"{len(table.family_ids)} families")
    order = sorted(range(len(probs)), key=lambda i: (-probs[i], table.family_ids[i]))
    ranked = tuple((table.family_ids[i], float(probs[i])) for i in order)
    top1, p1 = ranked[0]
    p2 = ranked[1][1] if len(ranked) > 1 else 0.0
    secondary = tuple(name for name, p in ranked[1:]
                      if p >= table.secondary_min_posterior)

    reason: str | None = None
    if not cover.usable:
        reason = "cover_incomplete"
    elif p1 < table.min_top1_posterior:
        reason = f"low_confidence:{p1:.3f}"
    elif (p1 - p2) < table.min_top1_top2_margin:
        reason = f"low_margin:{p1 - p2:.3f}"
    else:
        contradictions = consistency_reasons(table.spec(top1), cover, table)
        if contradictions:
            reason = "worldcover_inconsistent:" + ";".join(contradictions)

    return SceneLabel(
        crop_id=crop_id, primary_family=None if reason else top1,
        disputed=reason is not None, dispute_reason=reason,
        top1_family=top1, top1_posterior=p1, posterior=ranked,
        secondary_families=secondary, model_id=model_id,
        table_version=table.version)


# --- model paths (integration only) -----------------------------------------
def load_remoteclip(checkpoint: Path, arch: str = DEFAULT_ARCH, device: str = "cpu"):
    """Open the RemoteCLIP weights on top of an open_clip backbone. Network
    and torch are imported here, never at module import, so unit tests never
    pay for them or reach for them."""
    import open_clip
    import torch

    model, _, preprocess = open_clip.create_model_and_transforms(arch)
    state = torch.load(str(checkpoint), map_location="cpu")
    model.load_state_dict(state)
    model = model.to(device).eval()
    return model, preprocess, open_clip.get_tokenizer(arch)


def text_embeddings(model, tokenizer, table: FamilyTable, device: str = "cpu"):
    """One L2-normalised embedding per family: the mean of its prompt
    embeddings, which is the standard zero-shot prompt-ensembling recipe."""
    import numpy as np
    import torch

    rows = []
    with torch.no_grad():
        for spec in table.families:
            tokens = tokenizer(list(spec.prompts)).to(device)
            emb = model.encode_text(tokens).float()
            emb = emb / emb.norm(dim=-1, keepdim=True)
            mean = emb.mean(dim=0)
            rows.append((mean / mean.norm()).cpu().numpy())
    return np.stack(rows).astype(np.float64)


def image_embeddings(model, preprocess, png_paths: Sequence[Path],
                     device: str = "cpu", batch_size: int = 32):
    import numpy as np
    import torch
    from PIL import Image

    out = []
    with torch.no_grad():
        for start in range(0, len(png_paths), batch_size):
            batch = png_paths[start:start + batch_size]
            tensors = [preprocess(Image.open(p).convert("RGB")) for p in batch]
            stacked = torch.stack(tensors).to(device)
            emb = model.encode_image(stacked).float()
            emb = emb / emb.norm(dim=-1, keepdim=True)
            out.append(emb.cpu().numpy())
    return np.concatenate(out).astype(np.float64)


def _main(argv: Sequence[str] | None = None) -> int:
    """Explicitly-marked integration path: download the checkpoint and print
    its sha256, which packaging records as the labelling model's identity.

        python -m data.aerial.corpus.label_scene --download --arch ViT-B-32

    The checkpoint's own licence is NOT established. `package.py` records the
    model id and digest and the dataset card reports the labelling model's
    licence status as unverified - a shortfall, not a claim.
    """
    import argparse
    import hashlib

    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("--arch", default=DEFAULT_ARCH, choices=sorted(REMOTECLIP_FILES))
    args = parser.parse_args(argv)

    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id=REMOTECLIP_REPO,
                           filename=REMOTECLIP_FILES[args.arch])
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    print(f"{model_id(args.arch)}\n{path}\nsha256={digest}")
    return 0


if __name__ == "__main__":  # pragma: no cover - integration entry point
    raise SystemExit(_main())
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_label_scene.py -v`
Expected: PASS, 24 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `472 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/label_scene.py data/aerial/tests/test_corpus_label_scene.py
git commit -m "corpus: RemoteCLIP posterior and the two-source agreement rule

Parent §7: RemoteCLIP is not ground truth. Its argmax becomes the primary
family only where WorldCover does not contradict it; low confidence, a
narrow margin, an incomplete cover window or a contradicted predicate all
produce family_disputed, which keeps its secondary labels and leaves the
quota units. torch, open_clip and huggingface_hub are imported inside the
functions that need them, so no unit test loads a model."
```

---

## Task 6: `season.py` — the honest season adapter

**Files:**
- Create: `data/aerial/corpus/season.py`
- Test: `data/aerial/tests/test_corpus_season.py`

**Interfaces:**
- Consumes: `data.aerial.acquisition.{SEASONS, season_for}`, `CropCandidate`.
- Produces: `season_for_candidate(candidate) -> str`, `season_table(candidates) -> dict[str, str]`, `season_counts(seasons) -> dict[str, int]`, `season_counts_by_block(candidates, seasons) -> dict[tuple[str, str], int]`, `class SeasonShortfall(kind, block, season, count, description)`, `season_shortfalls(candidates, seasons) -> tuple[SeasonShortfall, ...]`, `MOSTLY_UNKNOWN_FRACTION`.

`data/aerial/acquisition.py` already owns every rule about what a date may claim. This module must **delegate**, never re-derive: a second copy of the season rules is exactly how a fabricated winter gets into the corpus.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_season.py`:

```python
"""Per-crop season, delegated to data/aerial/acquisition.py.

Design §7.4 and parent §8: season is REPORTED, never fabricated, and the
pilot will not claim winter coverage.

    python -m pytest data/aerial/tests/test_corpus_season.py -v
"""
from __future__ import annotations

from datetime import date

from data.aerial.acquisition import SEASONS
from data.aerial.corpus import season as season_mod
from data.aerial.corpus.season import (
    season_counts, season_counts_by_block, season_for_candidate,
    season_shortfalls, season_table,
)
from data.aerial.tests.corpus_factory import make_candidate


def test_a_real_summer_flight_is_summer():
    c = make_candidate(acquired_start=date(2022, 7, 14),
                       acquired_end=date(2022, 7, 14), acquired_precision="day")
    assert season_for_candidate(c) == "summer"


def test_a_year_precision_date_is_unknown_not_winter():
    """swisstopo reports YYYY-01-01T00:00:00Z, 600 of 600 sampled. Reading it
    literally would label Swiss summer photography as January winter."""
    c = make_candidate(acquired_start=date(2017, 1, 1),
                       acquired_end=date(2017, 12, 31), acquired_precision="year")
    assert season_for_candidate(c) == "unknown"


def test_a_range_crossing_a_season_boundary_is_unknown():
    """NZ LINZ carries the collection's flying-season range."""
    c = make_candidate(acquired_start=date(2022, 11, 25),
                       acquired_end=date(2023, 1, 22), acquired_precision="range",
                       centroid_lonlat=(174.76, -36.85))
    assert season_for_candidate(c) == "unknown"


def test_a_missing_date_is_unknown():
    c = make_candidate(acquired_start=None, acquired_end=None,
                       acquired_precision="year")
    assert season_for_candidate(c) == "unknown"


def test_the_southern_hemisphere_is_flipped_by_the_crop_centroid():
    c = make_candidate(acquired_start=date(2023, 1, 15),
                       acquired_end=date(2023, 1, 15), acquired_precision="day",
                       centroid_lonlat=(174.76, -36.85))
    assert season_for_candidate(c) == "summer"


def test_the_module_delegates_rather_than_reimplementing(monkeypatch):
    """A second copy of the season rules is how a fabricated winter gets in.
    This asserts the adapter calls acquisition.season_for with the crop's own
    latitude and nothing else."""
    seen = {}

    def fake(start, end, precision, *, latitude):
        seen.update(start=start, end=end, precision=precision, latitude=latitude)
        return "spring"

    monkeypatch.setattr(season_mod, "season_for", fake)
    c = make_candidate(acquired_start=date(2021, 4, 2),
                       acquired_end=date(2021, 4, 2), acquired_precision="day",
                       centroid_lonlat=(15.5, 46.05))
    assert season_for_candidate(c) == "spring"
    assert seen == {"start": date(2021, 4, 2), "end": date(2021, 4, 2),
                    "precision": "day", "latitude": 46.05}


def test_season_table_and_counts_cover_every_season_label():
    cands = (
        make_candidate(crop_id="a", acquired_start=date(2022, 7, 1),
                       acquired_end=date(2022, 7, 1), acquired_precision="day"),
        make_candidate(crop_id="b", acquired_start=None, acquired_end=None,
                       acquired_precision="year"),
    )
    table = season_table(cands)
    assert table == {"a": "summer", "b": "unknown"}
    counts = season_counts(table)
    assert set(counts) == set(SEASONS)
    assert counts["summer"] == 1
    assert counts["unknown"] == 1
    assert counts["winter"] == 0


def test_counts_are_reported_per_block():
    cands = (
        make_candidate(crop_id="a", block="naip", acquired_start=date(2022, 7, 1),
                       acquired_end=date(2022, 7, 1), acquired_precision="day"),
        make_candidate(crop_id="b", block="si_neighbours",
                       acquired_start=date(2021, 4, 2), acquired_end=date(2021, 4, 2),
                       acquired_precision="day"),
    )
    table = season_table(cands)
    counts = season_counts_by_block(cands, table)
    assert counts[("naip", "summer")] == 1
    assert counts[("si_neighbours", "spring")] == 1
    assert counts[("naip", "winter")] == 0


def test_absent_winter_is_reported_as_a_shortfall_not_relabelled():
    cands = (make_candidate(crop_id="a", block="naip",
                            acquired_start=date(2022, 7, 1),
                            acquired_end=date(2022, 7, 1),
                            acquired_precision="day"),)
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    kinds = {(s.kind, s.block, s.season) for s in shorts}
    assert ("winter_not_claimed", None, "winter") in kinds
    assert ("season_absent_in_block", "naip", "winter") in kinds
    assert all(s.count == 0 for s in shorts
               if s.kind in ("winter_not_claimed", "season_absent_in_block"))


def test_a_block_that_is_mostly_unknown_is_reported():
    cands = tuple(
        make_candidate(crop_id=f"s{i}", block="si_neighbours",
                       acquired_start=date(2017, 1, 1), acquired_end=date(2017, 12, 31),
                       acquired_precision="year")
        for i in range(4))
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    assert any(s.kind == "season_mostly_unknown" and s.block == "si_neighbours"
               for s in shorts)


def test_no_shortfall_is_emitted_for_a_block_with_all_four_seasons():
    days = {"winter": date(2022, 1, 10), "spring": date(2022, 4, 10),
            "summer": date(2022, 7, 10), "autumn": date(2022, 10, 10)}
    cands = tuple(make_candidate(crop_id=k, block="eu_rest", acquired_start=v,
                                 acquired_end=v, acquired_precision="day")
                  for k, v in days.items())
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    assert not [s for s in shorts if s.block == "eu_rest"]
    assert not [s for s in shorts if s.kind == "winter_not_claimed"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_season.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.season'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/season.py`:

```python
"""Per-crop season (parent §8, design §7.4).

A THIN ADAPTER over `data/aerial/acquisition.py`, which already owns every
rule about what a date may claim. This module contributes exactly two things
acquisition.py cannot know: which latitude to use (the crop centroid) and how
to aggregate and report the result.

There is deliberately no season logic here. A second copy of the rules is how
a fabricated winter would get into the corpus.

Design §7.4, measured: swisstopo dates are a YYYY-01-01 sentinel (600/600
sampled), so every swisstopo crop is `unknown`; NZ LINZ carries
season-crossing collection ranges, so most are `unknown`; NAIP is 64% Jun-Aug
with near-zero winter. Parent §8's "all seasons represented" will be UNMET.
It is reported here as a quantified shortfall and never satisfied by
relabelling.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Mapping, Sequence

from data.aerial.acquisition import SEASONS, season_for

REAL_SEASONS = tuple(s for s in SEASONS if s != "unknown")
# Above this share of `unknown` in a block, the block cannot support parent §8's
# per-block season quotas at all, which is itself a reportable fact.
MOSTLY_UNKNOWN_FRACTION = 0.5


def season_for_candidate(candidate) -> str:
    _lon, lat = candidate.centroid_lonlat
    return season_for(candidate.acquired_start, candidate.acquired_end,
                      candidate.acquired_precision, latitude=lat)


def season_table(candidates: Sequence) -> dict[str, str]:
    return {c.crop_id: season_for_candidate(c) for c in candidates}


def season_counts(seasons: Mapping[str, str]) -> dict[str, int]:
    counts = {s: 0 for s in SEASONS}
    for value in seasons.values():
        counts[value] += 1
    return counts


def season_counts_by_block(candidates: Sequence, seasons: Mapping[str, str]
                           ) -> dict[tuple[str, str], int]:
    blocks = sorted({c.block for c in candidates})
    counts = {(b, s): 0 for b in blocks for s in SEASONS}
    for c in candidates:
        counts[(c.block, seasons[c.crop_id])] += 1
    return counts


@dataclass(frozen=True)
class SeasonShortfall:
    kind: str
    block: str | None
    season: str | None
    count: int
    description: str


def season_shortfalls(candidates: Sequence, seasons: Mapping[str, str]
                      ) -> tuple[SeasonShortfall, ...]:
    """Every season parent §8 asks for and the corpus cannot supply."""
    out: list[SeasonShortfall] = []
    counts = season_counts(seasons)
    if counts["winter"] == 0:
        out.append(SeasonShortfall(
            kind="winter_not_claimed", block=None, season="winter", count=0,
            description=(
                "No crop in the corpus carries a trustworthy winter date. "
                "National mapping agencies avoid snow, cloud and low sun, and "
                "no Wave A source supplies northern-hemisphere winter imagery. "
                "Parent §8's 'all seasons represented' is UNMET; it is not "
                "satisfied by relabelling unknown dates as winter.")))

    per_block = season_counts_by_block(candidates, seasons)
    blocks = sorted({c.block for c in candidates})
    for block in blocks:
        total = sum(per_block[(block, s)] for s in SEASONS)
        for season in REAL_SEASONS:
            if per_block[(block, season)] == 0:
                out.append(SeasonShortfall(
                    kind="season_absent_in_block", block=block, season=season,
                    count=0,
                    description=(f"block {block} has no crop labelled {season}; "
                                 f"parent §8 enforces season quotas within each "
                                 f"block, so this quota is unfillable")))
        unknown = per_block[(block, "unknown")]
        if total and unknown / total > MOSTLY_UNKNOWN_FRACTION:
            out.append(SeasonShortfall(
                kind="season_mostly_unknown", block=block, season="unknown",
                count=unknown,
                description=(f"{unknown} of {total} crops in block {block} have "
                             f"no date good enough for a season; the block "
                             f"cannot support per-block season quotas")))
    return tuple(out)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_season.py -v`
Expected: PASS, 11 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `483 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/season.py data/aerial/tests/test_corpus_season.py
git commit -m "corpus: per-crop season as a thin adapter, plus the winter shortfall

acquisition.py already owns every rule about what a date may claim; this
module adds only the crop centroid's latitude and the reporting. A test
monkeypatches season_for to prove delegation, because a second copy of the
rules is exactly how a fabricated winter would get in. Absent winter is
emitted as a quantified shortfall, per design §7.4."
```

---

## Task 7: `allocate.py` part 1 — largest-remainder apportionment to 40 quota cells

**Files:**
- Create: `data/aerial/corpus/allocate.py`
- Test: `data/aerial/tests/test_corpus_allocate.py`

**Interfaces:**
- Consumes: `FamilyTable.shares` (Task 4).
- Produces: `BLOCKS: tuple[str, ...]`, `BLOCK_SHARES: Mapping[str, Fraction]`, `PILOT_TOTAL: int`, `largest_remainder(total, weights) -> dict[str, int]`, `class QuotaCell(block, family, target)` with `.key -> (block, family)`, `quota_table(total, family_shares) -> tuple[QuotaCell, ...]`.

Design §7.1: `target[block][family] = 50_000 × block_share × family_share`, integral by largest remainder, summing to exactly 50,000. Two-level apportionment (blocks first, then families inside each block) makes both marginals exact by construction rather than by luck.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_allocate.py`:

```python
"""The stratified allocator: quotas, caps, greedy fill, shortfall report
(design D6 and §7).

    python -m pytest data/aerial/tests/test_corpus_allocate.py -v
"""
from __future__ import annotations

from fractions import Fraction

import pytest

from data.aerial.corpus.allocate import (
    BLOCKS, BLOCK_SHARES, PILOT_TOTAL, largest_remainder, quota_table,
)
from data.aerial.corpus.label_scene import load_family_table

FAMILY_SHARES = load_family_table().shares


def test_block_shares_are_the_pilot_numbers():
    assert PILOT_TOTAL == 50_000
    assert BLOCKS == ("si_neighbours", "eu_rest", "naip", "southern")
    assert BLOCK_SHARES["si_neighbours"] == Fraction(20, 100)
    assert BLOCK_SHARES["eu_rest"] == Fraction(30, 100)
    assert BLOCK_SHARES["naip"] == Fraction(35, 100)
    assert BLOCK_SHARES["southern"] == Fraction(15, 100)
    assert sum(BLOCK_SHARES.values()) == Fraction(1)


def test_largest_remainder_sums_exactly():
    out = largest_remainder(7, {"a": Fraction(1, 3), "b": Fraction(1, 3),
                                "c": Fraction(1, 3)})
    assert sum(out.values()) == 7
    assert sorted(out.values()) == [2, 2, 3]


def test_largest_remainder_ties_break_on_key():
    out = largest_remainder(1, {"b": Fraction(1, 2), "a": Fraction(1, 2)})
    assert out == {"a": 1, "b": 0}


def test_largest_remainder_refuses_a_negative_total():
    with pytest.raises(ValueError, match="must not be negative"):
        largest_remainder(-1, {"a": Fraction(1)})


def test_the_pilot_quota_table_is_exactly_the_design_numbers():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    got = {(c.block, c.family): c.target for c in cells}
    assert len(cells) == 40
    assert sum(c.target for c in cells) == 50_000
    assert got[("si_neighbours", "agriculture")] == 2200
    assert got[("si_neighbours", "forest")] == 1800
    assert got[("si_neighbours", "rural_village")] == 1500
    assert got[("si_neighbours", "suburban")] == 1200
    assert got[("si_neighbours", "dense_urban")] == 800
    assert got[("si_neighbours", "industrial")] == 700
    assert got[("si_neighbours", "transport")] == 500
    assert got[("si_neighbours", "water")] == 500
    assert got[("si_neighbours", "mountain")] == 400
    assert got[("si_neighbours", "construction")] == 400
    assert got[("eu_rest", "agriculture")] == 3300
    assert got[("eu_rest", "construction")] == 600
    assert got[("naip", "agriculture")] == 3850
    assert got[("naip", "industrial")] == 1225
    assert got[("naip", "construction")] == 700
    assert got[("southern", "agriculture")] == 1650
    # design §7.1 names these two as the smallest cells in the pilot
    assert got[("southern", "mountain")] == 300
    assert got[("southern", "construction")] == 300


def test_block_totals_are_the_pilot_shares():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for block, total in (("si_neighbours", 10_000), ("eu_rest", 15_000),
                         ("naip", 17_500), ("southern", 7_500)):
        assert sum(c.target for c in cells if c.block == block) == total


def test_block_shares_hold_inside_every_scene_family():
    """Design §7.1: block shares are enforced WITHIN each scene family, which
    is stronger than independent marginals."""
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for family in FAMILY_SHARES:
        row = {c.block: c.target for c in cells if c.family == family}
        total = sum(row.values())
        assert row["si_neighbours"] / total == pytest.approx(0.20)
        assert row["eu_rest"] / total == pytest.approx(0.30)
        assert row["naip"] / total == pytest.approx(0.35)
        assert row["southern"] / total == pytest.approx(0.15)


def test_family_totals_are_the_parent_shares():
    cells = quota_table(PILOT_TOTAL, FAMILY_SHARES)
    for family, share in FAMILY_SHARES.items():
        total = sum(c.target for c in cells if c.family == family)
        assert total == int(share * PILOT_TOTAL)


def test_an_odd_total_still_sums_exactly():
    cells = quota_table(1_001, FAMILY_SHARES)
    assert sum(c.target for c in cells) == 1_001
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.allocate'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/allocate.py`:

```python
"""The deterministic stratified allocator (design D6, §7.1, §7.2).

Selection is ONE constrained allocation over a labelled candidate pool, not a
pipeline of filters (design §1). Everything upstream produces candidates with
labels; this module decides what ships, and says exactly what it could not do.

Design §7.1: block shares are enforced WITHIN each scene family, so the quota
cell target is the exact product

    target[block][family] = 50_000 * block_share[block] * family_share[family]

Apportionment is two-level - blocks first, then families inside each block -
so both marginals are exact by construction rather than by arithmetic luck,
and the 40 cells sum to exactly 50,000.

Shares are `Fraction`s, not floats: 0.35 * 0.07 * 50000 is 1224.9999999999998
in binary floating point, and a quota table that sums to 49,999 because of
that is a bug nobody would find.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping

BLOCKS = ("si_neighbours", "eu_rest", "naip", "southern")
BLOCK_SHARES: Mapping[str, Fraction] = MappingProxyType({
    "si_neighbours": Fraction(20, 100),
    "eu_rest": Fraction(30, 100),
    "naip": Fraction(35, 100),
    "southern": Fraction(15, 100),
})
PILOT_TOTAL = 50_000


def largest_remainder(total: int, weights: Mapping[str, Fraction]) -> dict[str, int]:
    """Apportion `total` across `weights` so the parts sum to exactly `total`.
    Ties on the remainder break on the key, so the result is deterministic."""
    if total < 0:
        raise ValueError("total must not be negative")
    denom = sum(Fraction(w) for w in weights.values())
    if denom <= 0:
        raise ValueError("weights must sum to a positive value")
    ideal = {k: Fraction(total) * Fraction(w) / denom for k, w in weights.items()}
    out = {k: int(v) for k, v in ideal.items()}
    remaining = total - sum(out.values())
    order = sorted(weights, key=lambda k: (-(ideal[k] - out[k]), str(k)))
    for k in order[:remaining]:
        out[k] += 1
    return out


@dataclass(frozen=True)
class QuotaCell:
    block: str
    family: str
    target: int

    @property
    def key(self) -> tuple[str, str]:
        return (self.block, self.family)


def quota_table(total: int, family_shares: Mapping[str, Fraction]
                ) -> tuple[QuotaCell, ...]:
    per_block = largest_remainder(total, dict(BLOCK_SHARES))
    cells: list[QuotaCell] = []
    for block in BLOCKS:
        per_family = largest_remainder(per_block[block], dict(family_shares))
        for family in family_shares:
            cells.append(QuotaCell(block, family, per_family[family]))
    return tuple(cells)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: PASS, 9 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `492 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/allocate.py data/aerial/tests/test_corpus_allocate.py
git commit -m "corpus: largest-remainder quota table, 40 cells summing to 50,000

Design §7.1's block-within-family rule, apportioned in two levels so both
marginals are exact by construction. Shares are Fractions: 0.35*0.07*50000
is not 1225 in binary floating point."
```

---

## Task 8: `allocate.py` part 2 — the incremental cap ledger

**Files:**
- Modify: `data/aerial/corpus/allocate.py` (append)
- Test: `data/aerial/tests/test_corpus_allocate.py` (append)

**Interfaces:**
- Consumes: `data.aerial.corpus.proximity.SpatialIndex` (Task 2).
- Produces: `CAP_NAMES: tuple[str, ...]`, `class Caps` (frozen; `provider_share`, `survey_share`, `admin_region_share`, `per_source_tile`, `per_spatial_cell_default`, `per_spatial_cell_by_block`, `min_separation_m`, `provider_cap_exempt_blocks`, `spatial_cell_limit(block) -> int`), `class CapLedger(caps, block_targets)` with `limit(name, block) -> int`, `blocking_cap(candidate) -> str | None`, `admit(candidate)`, `release(candidate)`, `count(name, key) -> int`.

Design §7.2's six caps, all hard upper bounds, all evaluated incrementally. `blocking_cap` returns the **first** cap in the declared order that would be violated; the fill loop counts rejections per cap, so a cell blocked by two caps shows both in aggregate.

The two calibrations that must not be silently changed, per design §7.2: **si_neighbours gets 30 crops per 10 km cell, not 12** (parent §3 draws the block at ~30% sampling density; a 12% cap would contradict the parent spec rather than tighten it), and **the provider cap does not apply to `naip` or `southern`** (parent §3 defines those blocks as single programmes; a provider cap there is infeasible by construction).

- [ ] **Step 1: Write the failing test (append)**

Append to `data/aerial/tests/test_corpus_allocate.py`:

```python
# --- caps ---------------------------------------------------------------
import math
from dataclasses import dataclass, replace

from data.aerial.corpus.allocate import CAP_NAMES, CapLedger, Caps

_M_PER_DEG = math.pi * 6_371_007.181 / 180.0

# Caps deliberately out of the way, for tests about fill logic rather than
# caps. The share caps are fractions OF THE BLOCK TARGET, and these unit tests
# use targets of 5-20 crops, where int(0.15 * 5) == 0 would block everything.
LOOSE = Caps(provider_share=Fraction(10), survey_share=Fraction(10),
             admin_region_share=Fraction(10), per_source_tile=999,
             per_spatial_cell_default=999)


@dataclass(frozen=True)
class C:
    """The subset of CropCandidate the allocator reads. Kept local so that a
    cap test states its own inputs; end-to-end tests use corpus_factory."""
    crop_id: str
    block: str = "naip"
    provider: str = "usda"
    survey_id: str = "s0"
    admin_region: str = "R0"
    tile_id: str = "t0"
    spatial_cell_id: str = "c0"
    centroid_lonlat: tuple = (15.0, 46.0)
    quality_score: float = 0.9
    qc_status: str = "pass"
    dedup_survivor: bool = True


def test_cap_names_are_the_documented_six():
    assert CAP_NAMES == ("provider", "survey", "admin_region", "source_tile",
                         "spatial_cell", "min_separation")


def test_default_caps_are_the_design_numbers():
    caps = Caps()
    assert caps.provider_share == Fraction(50, 100)
    assert caps.survey_share == Fraction(15, 100)
    assert caps.admin_region_share == Fraction(20, 100)
    assert caps.per_source_tile == 4
    assert caps.min_separation_m == 2_000.0


def test_provider_cap_binds_at_half_the_block_target():
    ledger = CapLedger(Caps(), {"eu_rest": 15_000})
    assert ledger.limit("provider", "eu_rest") == 7_500
    assert ledger.limit("survey", "eu_rest") == 2_250
    assert ledger.limit("admin_region", "eu_rest") == 3_000


def test_provider_cap_is_not_applied_to_naip_or_southern():
    """Design §7.2: parent §3 DEFINES those blocks as single programmes."""
    assert Caps().provider_cap_exempt_blocks == frozenset({"naip", "southern"})
    ledger = CapLedger(replace(LOOSE, provider_share=Fraction(50, 100)), {"naip": 4})
    for i in range(4):
        c = C(crop_id=f"x{i}", block="naip", tile_id=f"t{i}",
              spatial_cell_id=f"c{i}", centroid_lonlat=(15.0 + i * 0.1, 46.0))
        assert ledger.blocking_cap(c) != "provider"
        ledger.admit(c)


def test_provider_cap_does_apply_to_the_other_two_blocks():
    ledger = CapLedger(replace(LOOSE, provider_share=Fraction(50, 100)),
                       {"eu_rest": 4})
    for i in range(2):
        ledger.admit(C(crop_id=f"x{i}", block="eu_rest", tile_id=f"t{i}",
                       spatial_cell_id=f"c{i}",
                       centroid_lonlat=(15.0 + i * 0.1, 46.0)))
    blocked = C(crop_id="x9", block="eu_rest", tile_id="t9",
                spatial_cell_id="c9", centroid_lonlat=(16.0, 46.0))
    assert ledger.blocking_cap(blocked) == "provider"


def test_source_tile_cap_is_four():
    ledger = CapLedger(replace(LOOSE, per_source_tile=4), {"naip": 1000})
    for i in range(4):
        ledger.admit(C(crop_id=f"x{i}", tile_id="same", spatial_cell_id=f"c{i}",
                       centroid_lonlat=(15.0 + i * 0.1, 46.0)))
    blocked = C(crop_id="x4", tile_id="same", spatial_cell_id="c9",
                centroid_lonlat=(15.9, 46.0))
    assert ledger.blocking_cap(blocked) == "source_tile"


def test_spatial_cell_cap_is_thirty_for_si_neighbours_and_twelve_elsewhere():
    """Design §7.2: parent §3 draws si_neighbours at ~30% sampling density, so
    a 12-crop cap there would contradict the parent spec, not tighten it."""
    caps = Caps()
    assert caps.spatial_cell_limit("si_neighbours") == 30
    assert caps.spatial_cell_limit("eu_rest") == 12
    assert caps.spatial_cell_limit("naip") == 12
    assert caps.spatial_cell_limit("southern") == 12


def test_minimum_separation_blocks_a_near_neighbour():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    ledger.admit(C(crop_id="a", tile_id="t1", spatial_cell_id="c1",
                   centroid_lonlat=(15.0, 46.0)))
    near = C(crop_id="b", tile_id="t2", spatial_cell_id="c2",
             centroid_lonlat=(15.0, 46.0 + 1_500.0 / _M_PER_DEG))
    far = C(crop_id="c", tile_id="t3", spatial_cell_id="c3",
            centroid_lonlat=(15.0, 46.0 + 2_500.0 / _M_PER_DEG))
    assert ledger.blocking_cap(near) == "min_separation"
    assert ledger.blocking_cap(far) is None


def test_release_undoes_admit():
    """The entropy repair swaps crops in and out, so the ledger must be
    reversible or a swap would leak a count."""
    ledger = CapLedger(replace(LOOSE, per_source_tile=4), {"naip": 1000})
    c = C(crop_id="a", tile_id="t1", spatial_cell_id="c1")
    ledger.admit(c)
    ledger.release(c)
    assert ledger.count("source_tile", "t1") == 0
    assert ledger.blocking_cap(C(crop_id="b", tile_id="t1",
                                 spatial_cell_id="c1")) is None


def test_releasing_a_crop_that_was_never_admitted_is_an_error():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    with pytest.raises(KeyError):
        ledger.release(C(crop_id="ghost"))


def test_admit_refuses_a_blocked_candidate():
    ledger = CapLedger(LOOSE, {"naip": 1000})
    ledger.admit(C(crop_id="a", tile_id="t1", spatial_cell_id="c1"))
    with pytest.raises(ValueError, match="min_separation"):
        ledger.admit(C(crop_id="b", tile_id="t2", spatial_cell_id="c2"))
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: FAIL — `ImportError: cannot import name 'CapLedger' from 'data.aerial.corpus.allocate'`.

- [ ] **Step 3: Implement (append)**

Append to `data/aerial/corpus/allocate.py`:

```python
from collections import defaultdict
from dataclasses import field

from data.aerial.corpus.proximity import SpatialIndex

# Evaluation order. `blocking_cap` names the FIRST cap that would be violated;
# the fill loop counts rejections per cap, so a cell blocked by two caps shows
# both in aggregate in the shortfall report.
CAP_NAMES = ("provider", "survey", "admin_region", "source_tile",
             "spatial_cell", "min_separation")


@dataclass(frozen=True)
class Caps:
    """Design §7.2. Hard upper bounds, evaluated incrementally.

    Two calibrations must not be silently changed:

    * `si_neighbours` gets 30 crops per 10 km cell, not 12. Parent §3 states
      that block is drawn at "~30% sampling density"; a 12% cap would be
      stricter than the parent spec's own design for the block, which is a
      contradiction, not rigour.
    * The provider cap does NOT apply to `naip` or `southern`. Parent §3
      DEFINES those blocks as single programmes (USDA NAIP; NZ LINZ and
      verified-open southern), so a provider cap makes them infeasible by
      construction. Anti-dominance there is carried by the survey,
      administrative-region, source-tile, spatial-cell and separation caps,
      which the dataset card states explicitly rather than leaving implicit.
    """
    provider_share: Fraction = Fraction(50, 100)
    survey_share: Fraction = Fraction(15, 100)
    admin_region_share: Fraction = Fraction(20, 100)
    per_source_tile: int = 4
    per_spatial_cell_default: int = 12
    per_spatial_cell_by_block: Mapping[str, int] = field(
        default_factory=lambda: MappingProxyType({"si_neighbours": 30}))
    min_separation_m: float = 2_000.0
    provider_cap_exempt_blocks: frozenset = frozenset({"naip", "southern"})

    def spatial_cell_limit(self, block: str) -> int:
        return self.per_spatial_cell_by_block.get(block, self.per_spatial_cell_default)


class CapLedger:
    """Incremental cap state. `blocking_cap` never mutates; `admit` and
    `release` are exact inverses, which the entropy repair (Task 10) relies on
    when it swaps a crop out to try another in."""

    _SHARE_CAPS = ("provider", "survey", "admin_region")

    def __init__(self, caps: Caps, block_targets: Mapping[str, int]) -> None:
        self.caps = caps
        self.block_targets = dict(block_targets)
        self._counts: dict[str, dict] = {
            name: defaultdict(int) for name in
            ("provider", "survey", "admin_region", "source_tile", "spatial_cell")}
        self._sep = SpatialIndex(caps.min_separation_m)

    def limit(self, name: str, block: str) -> int:
        share = {"provider": self.caps.provider_share,
                 "survey": self.caps.survey_share,
                 "admin_region": self.caps.admin_region_share}[name]
        return int(Fraction(share) * self.block_targets.get(block, 0))

    @staticmethod
    def _keys(c) -> dict[str, object]:
        return {"provider": (c.block, c.provider),
                "survey": (c.block, c.survey_id),
                "admin_region": (c.block, c.admin_region),
                "source_tile": c.tile_id,
                "spatial_cell": c.spatial_cell_id}

    def blocking_cap(self, c) -> str | None:
        keys = self._keys(c)
        if c.block not in self.caps.provider_cap_exempt_blocks:
            if self._counts["provider"][keys["provider"]] >= self.limit("provider", c.block):
                return "provider"
        for name in ("survey", "admin_region"):
            if self._counts[name][keys[name]] >= self.limit(name, c.block):
                return name
        if self._counts["source_tile"][keys["source_tile"]] >= self.caps.per_source_tile:
            return "source_tile"
        if (self._counts["spatial_cell"][keys["spatial_cell"]]
                >= self.caps.spatial_cell_limit(c.block)):
            return "spatial_cell"
        lon, lat = c.centroid_lonlat
        if self._sep.any_within(lon, lat, exclude=c.crop_id) is not None:
            return "min_separation"
        return None

    def admit(self, c) -> None:
        blocking = self.blocking_cap(c)
        if blocking is not None:
            raise ValueError(f"{c.crop_id} is blocked by the {blocking} cap")
        for name, key in self._keys(c).items():
            self._counts[name][key] += 1
        lon, lat = c.centroid_lonlat
        self._sep.add(c.crop_id, lon, lat)

    def release(self, c) -> None:
        if c.crop_id not in self._sep:
            raise KeyError(f"{c.crop_id} was never admitted")
        for name, key in self._keys(c).items():
            self._counts[name][key] -= 1
        self._sep.remove(c.crop_id)

    def count(self, name: str, key) -> int:
        return self._counts[name][key]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: PASS, 20 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `503 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/allocate.py data/aerial/tests/test_corpus_allocate.py
git commit -m "corpus: incremental cap ledger for design §7.2's six caps

admit and release are exact inverses so the entropy repair can swap without
leaking a count. The two deliberate calibrations - 30 crops per cell in
si_neighbours, and no provider cap on naip or southern - are asserted by
name so a later 'tightening' has to argue with a test."
```

---

## Task 9: `allocate.py` part 3 — greedy fill, within-block re-apportionment, shortfall report

**Files:**
- Modify: `data/aerial/corpus/allocate.py` (append)
- Test: `data/aerial/tests/test_corpus_allocate.py` (append)

**Interfaces:**
- Consumes: `Caps`, `CapLedger`, `QuotaCell` (Tasks 7–8); `CoverLabel.usable/.is_transition`; `SceneLabel.disputed/.primary_family`.
- Produces: `eligibility(candidates, cover, scene) -> tuple[list, dict[str, str]]`, `class CellReport` (with `.binding_caps`), `class BlockReport`, `class AllocationResult` (with `.shortfall_cells`), `allocate(candidates, *, cover, scene, quotas, family_shares, caps=None, seed="pilot-v1") -> AllocationResult`.

Fill order is **scarcest cell first** (`eligible_count / target` ascending): a cell whose supply barely covers its target must be served before an abundant cell spends the block's shared provider, survey and region budget. Within a cell, candidates go in `quality_score` order with a seeded hash tie-break, so the result is reproducible and seed-sensitive without being random.

Once a candidate has been rejected by a cap it is not retried, because during fill the caps are monotone — counts only ever rise — so a rejected candidate stays rejected. The entropy repair (Task 10), which can lower a count, therefore re-scans the whole cell pool rather than resuming the cursor.

- [ ] **Step 1: Write the failing test (append)**

Append to `data/aerial/tests/test_corpus_allocate.py`:

```python
# --- fill and shortfall -------------------------------------------------
from data.aerial.corpus.allocate import QuotaCell, allocate


@dataclass(frozen=True)
class Cov:
    usable: bool = True
    is_transition: bool = False


@dataclass(frozen=True)
class Sc:
    primary_family: str = "agriculture"
    disputed: bool = False


def pool(n, *, block="naip", family="agriculture", step_m=3_000.0,
         transition=False, **over):
    """`n` candidates on a 20-wide grid `step_m` apart, quality descending."""
    cands, cover, scene = [], {}, {}
    for i in range(n):
        cid = f"{block}_{family}_{i:04d}"
        lat = 46.0 + (i // 20) * step_m / _M_PER_DEG
        lon = 15.0 + (i % 20) * step_m / (_M_PER_DEG * math.cos(math.radians(46.0)))
        cands.append(C(crop_id=cid, block=block, centroid_lonlat=(lon, lat),
                       tile_id=f"{block}_{family}_tile{i // 4}",
                       spatial_cell_id=f"{block}_{family}_cell{i // 8}",
                       quality_score=1.0 - i / (10.0 * n), **over))
        cover[cid] = Cov(is_transition=transition)
        scene[cid] = Sc(primary_family=family)
    return cands, cover, scene


def merge(*pools):
    cands, cover, scene = [], {}, {}
    for cc, cv, sc in pools:
        cands.extend(cc)
        cover.update(cv)
        scene.update(sc)
    return cands, cover, scene


def quotas(targets):
    return tuple(QuotaCell(b, f, t) for (b, f), t in targets.items())


def test_a_cell_fills_in_quality_order():
    cands, cover, scene = pool(20)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 5}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert len(res.selected) == 5
    assert res.selected == tuple(sorted(c.crop_id for c in cands[:5]))


def test_ineligible_crops_are_excluded_with_a_reason():
    cands, cover, scene = pool(6)
    scene[cands[0].crop_id] = Sc(disputed=True)
    cands[1] = replace(cands[1], qc_status="reject_cloud")
    cands[2] = replace(cands[2], dedup_survivor=False)
    cover[cands[3].crop_id] = Cov(usable=False)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.excluded[cands[0].crop_id] == "family_disputed"
    assert res.excluded[cands[1].crop_id] == "qc:reject_cloud"
    assert res.excluded[cands[2].crop_id] == "dedup_non_survivor"
    assert res.excluded[cands[3].crop_id] == "cover_incomplete"
    assert len(res.selected) == 2


def test_the_shortfall_report_names_the_binding_cap_and_counts_it():
    cands, cover, scene = pool(40)
    cands = [replace(c, tile_id="one_tile") for c in cands]
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 20}),
                   family_shares=FAMILY_SHARES,
                   caps=replace(LOOSE, per_source_tile=4))
    cell = res.cells[0]
    assert cell.filled == 4
    assert cell.deficit == 16
    assert cell.binding_caps == ("source_tile",)
    assert dict(cell.rejections)["source_tile"] == 36
    assert res.shortfall_cells == (cell,)


def test_an_exhausted_pool_is_reported_without_a_cap():
    cands, cover, scene = pool(3)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.cells[0].deficit == 7
    assert res.cells[0].eligible == 3
    assert res.cells[0].eligible_exhausted is True
    assert res.cells[0].rejections == ()


def test_a_shortfall_is_reapportioned_inside_its_block_only():
    """Design D6 step 3: a scene shortfall must never move the block shares."""
    cands, cover, scene = merge(
        pool(2, block="naip", family="agriculture"),
        pool(40, block="naip", family="forest"),
        pool(40, block="eu_rest", family="agriculture"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10,
                                  ("naip", "forest"): 10,
                                  ("eu_rest", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    by = {(c.block, c.family): c for c in res.cells}
    assert by[("naip", "agriculture")].filled == 2
    assert by[("naip", "forest")].filled == 18
    assert by[("naip", "forest")].absorbed == 8
    assert by[("eu_rest", "agriculture")].filled == 10
    assert by[("eu_rest", "agriculture")].absorbed == 0
    blocks = {b.block: b for b in res.blocks}
    assert blocks["naip"].filled == 20
    assert blocks["naip"].deficit == 0


def test_a_block_that_cannot_be_filled_reports_a_block_deficit():
    cands, cover, scene = pool(3, block="southern", family="agriculture")
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("southern", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    blocks = {b.block: b for b in res.blocks}
    assert blocks["southern"].target == 10
    assert blocks["southern"].filled == 3
    assert blocks["southern"].deficit == 7


def test_allocation_is_deterministic_and_seed_sensitive():
    cands, cover, scene = pool(20)
    cands = [replace(c, quality_score=0.5) for c in cands]
    kw = dict(cover=cover, scene=scene,
              quotas=quotas({("naip", "agriculture"): 5}),
              family_shares=FAMILY_SHARES, caps=LOOSE)
    assert allocate(cands, seed="one", **kw).selected == \
        allocate(cands, seed="one", **kw).selected
    assert allocate(cands, seed="one", **kw).selected != \
        allocate(cands, seed="two", **kw).selected


def test_every_selected_crop_is_recorded_against_its_cell():
    cands, cover, scene = merge(pool(6, family="agriculture"),
                                pool(6, family="forest"))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 3,
                                  ("naip", "forest"): 3}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert sorted(cid for ids in res.by_cell.values() for cid in ids) == \
        list(res.selected)
    assert len(res.by_cell[("naip", "agriculture")]) == 3
    assert len(res.by_cell[("naip", "forest")]) == 3
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: FAIL — `ImportError: cannot import name 'allocate' from 'data.aerial.corpus.allocate'`.

- [ ] **Step 3: Implement (append)**

Append to `data/aerial/corpus/allocate.py`:

```python
import hashlib
from typing import Sequence


def _tiebreak(seed: str, crop_id: str) -> str:
    return hashlib.blake2b(f"{seed}|{crop_id}".encode(), digest_size=8).hexdigest()


def eligibility(candidates: Sequence, cover: Mapping, scene: Mapping
                ) -> tuple[list, dict[str, str]]:
    """Split the pool into quota-eligible crops and everything else, with a
    reason for every exclusion (design §5 invariant 5)."""
    ok, excluded = [], {}
    for c in candidates:
        if c.qc_status != "pass":
            excluded[c.crop_id] = f"qc:{c.qc_status}"
        elif not c.dedup_survivor:
            excluded[c.crop_id] = "dedup_non_survivor"
        elif c.crop_id not in cover or not cover[c.crop_id].usable:
            excluded[c.crop_id] = "cover_incomplete"
        elif c.crop_id not in scene:
            excluded[c.crop_id] = "scene_unlabelled"
        elif scene[c.crop_id].disputed:
            excluded[c.crop_id] = "family_disputed"
        elif c.block not in BLOCKS:
            excluded[c.crop_id] = f"unknown_block:{c.block}"
        else:
            ok.append(c)
    return ok, excluded


@dataclass(frozen=True)
class CellReport:
    block: str
    family: str
    target: int
    filled: int
    absorbed: int
    deficit: int
    eligible: int
    eligible_exhausted: bool
    rejections: tuple[tuple[str, int], ...]

    @property
    def binding_caps(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.rejections)


@dataclass(frozen=True)
class BlockReport:
    block: str
    target: int
    filled: int
    deficit: int


@dataclass(frozen=True)
class AllocationResult:
    selected: tuple[str, ...]
    by_cell: Mapping[tuple[str, str], tuple[str, ...]]
    cells: tuple[CellReport, ...]
    blocks: tuple[BlockReport, ...]
    excluded: Mapping[str, str]
    seed: str
    transition_fraction: float
    transition_swaps: int
    caps: Caps

    @property
    def shortfall_cells(self) -> tuple[CellReport, ...]:
        return tuple(c for c in self.cells if c.deficit > 0)


class _Allocation:
    """Mutable fill state. Private: the public surface is `allocate`."""

    def __init__(self, candidates, cover, scene, quotas, family_shares, caps, seed):
        self.cover, self.scene, self.quotas = cover, scene, quotas
        self.family_shares, self.caps, self.seed = family_shares, caps, seed
        self.eligible, self.excluded = eligibility(candidates, cover, scene)
        self.by_cell: dict[tuple[str, str], list] = defaultdict(list)
        for c in self.eligible:
            self.by_cell[(c.block, scene[c.crop_id].primary_family)].append(c)
        for pool in self.by_cell.values():
            pool.sort(key=lambda c: (-c.quality_score, _tiebreak(seed, c.crop_id)))
        self.by_id = {c.crop_id: c for c in self.eligible}
        self.block_targets = {b: sum(q.target for q in quotas if q.block == b)
                              for b in BLOCKS}
        self.ledger = CapLedger(caps, self.block_targets)
        self.cursor = {q.key: 0 for q in quotas}
        self.filled = {q.key: 0 for q in quotas}
        self.absorbed = {q.key: 0 for q in quotas}
        self.rejections = {q.key: defaultdict(int) for q in quotas}
        self.selected: dict[str, tuple[str, str]] = {}
        self.members: dict[tuple[str, str], list[str]] = {q.key: [] for q in quotas}

    def fill(self, key, want: int) -> int:
        """Take up to `want` more crops into `key`. The cursor never rewinds:
        during fill the caps are monotone, so a candidate a cap rejected once
        stays rejected."""
        pool = self.by_cell.get(key, [])
        i, taken = self.cursor[key], 0
        while taken < want and i < len(pool):
            c = pool[i]
            i += 1
            blocking = self.ledger.blocking_cap(c)
            if blocking is not None:
                self.rejections[key][blocking] += 1
                continue
            self.ledger.admit(c)
            self.selected[c.crop_id] = key
            self.members[key].append(c.crop_id)
            taken += 1
        self.cursor[key] = i
        return taken

    def _order(self, q):
        """Scarcest cell first: a cell whose supply barely covers its target
        must be served before an abundant one spends the block's shared
        provider, survey and region budget."""
        n = len(self.by_cell.get(q.key, ()))
        if q.target == 0:
            return (1, Fraction(0), q.block, q.family)
        return (0, Fraction(n, q.target), q.block, q.family)

    def run_fill(self) -> None:
        for q in sorted(self.quotas, key=self._order):
            self.filled[q.key] += self.fill(q.key, q.target)

    def run_reapportion(self) -> None:
        """Design D6 step 3: a shortfall is re-apportioned WITHIN the same
        block, so a scene shortfall never silently changes the block shares."""
        for block in BLOCKS:
            cells = [q for q in self.quotas if q.block == block]
            deficit = sum(max(0, q.target - self.filled[q.key]) for q in cells)
            while deficit > 0:
                absorbers = [q for q in cells
                             if self.cursor[q.key] < len(self.by_cell.get(q.key, ()))]
                if not absorbers:
                    break
                extra = largest_remainder(
                    deficit, {f"{q.block}|{q.family}": self.family_shares[q.family]
                              for q in absorbers})
                progress = 0
                for q in absorbers:
                    want = extra[f"{q.block}|{q.family}"]
                    if want <= 0:
                        continue
                    got = self.fill(q.key, want)
                    self.filled[q.key] += got
                    self.absorbed[q.key] += got
                    progress += got
                    deficit -= got
                if progress == 0:
                    break

    def transition_count(self) -> int:
        return sum(1 for cid in self.selected if self.cover[cid].is_transition)

    def result(self, swaps: int) -> AllocationResult:
        cells = tuple(CellReport(
            block=q.block, family=q.family, target=q.target,
            filled=self.filled[q.key], absorbed=self.absorbed[q.key],
            deficit=max(0, q.target - self.filled[q.key]),
            eligible=len(self.by_cell.get(q.key, ())),
            eligible_exhausted=self.cursor[q.key] >= len(self.by_cell.get(q.key, ())),
            rejections=tuple(sorted((k, v) for k, v in self.rejections[q.key].items()
                                    if v)),
        ) for q in self.quotas)
        blocks = tuple(BlockReport(
            block=b, target=self.block_targets[b],
            filled=sum(self.filled[q.key] for q in self.quotas if q.block == b),
            deficit=max(0, self.block_targets[b]
                        - sum(self.filled[q.key] for q in self.quotas if q.block == b)),
        ) for b in BLOCKS)
        total = len(self.selected)
        return AllocationResult(
            selected=tuple(sorted(self.selected)),
            by_cell={k: tuple(v) for k, v in self.members.items() if v},
            cells=cells, blocks=blocks, excluded=self.excluded, seed=self.seed,
            transition_fraction=(self.transition_count() / total) if total else 0.0,
            transition_swaps=swaps, caps=self.caps)


def allocate(candidates: Sequence, *, cover: Mapping, scene: Mapping,
             quotas: Sequence[QuotaCell], family_shares: Mapping[str, Fraction],
             caps: Caps | None = None, seed: str = "pilot-v1") -> AllocationResult:
    state = _Allocation(candidates, cover, scene, quotas, family_shares,
                        caps or Caps(), seed)
    state.run_fill()
    state.run_reapportion()
    return state.result(0)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: PASS, 28 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `511 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/allocate.py data/aerial/tests/test_corpus_allocate.py
git commit -m "corpus: greedy fill, within-block re-apportionment, shortfall report

Scarcest cell first, quality order inside a cell with a seeded hash
tie-break. Deficits are re-apportioned inside the block only, so a scene
shortfall never moves the block shares (design D6 step 3), and every
unfilled cell reports its deficit, whether its pool was exhausted, and how
many candidates each cap rejected."
```

---

## Task 10: `allocate.py` part 4 — transition-entropy repair

**Files:**
- Modify: `data/aerial/corpus/allocate.py`
- Test: `data/aerial/tests/test_corpus_allocate.py` (append)

**Interfaces:**
- Consumes: `CapLedger.release/.admit`, `CoverLabel.is_transition`.
- Produces: `MIN_TRANSITION_FRACTION: Fraction`, `_Allocation.run_entropy_repair(min_fraction) -> int`, and `allocate(..., min_transition_fraction=MIN_TRANSITION_FRACTION)`.

Parent §7's transition quota is ≥ 30% of crops above the entropy threshold. Design D6 makes it a **post-fill repair**: swap a low-entropy selected crop for a high-entropy alternate **inside the same quota cell**, so no other constraint moves. Every swap is cap-checked after the release, and a swap that no cap will accept is rolled back exactly.

- [ ] **Step 1: Write the failing test (append)**

Append to `data/aerial/tests/test_corpus_allocate.py`:

```python
# --- transition-entropy repair ------------------------------------------
from data.aerial.corpus.allocate import MIN_TRANSITION_FRACTION


def test_the_transition_quota_is_thirty_percent():
    assert MIN_TRANSITION_FRACTION == Fraction(30, 100)


def test_entropy_repair_swaps_within_the_cell_until_the_quota_is_met():
    cands, cover, scene = pool(20)
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i >= 10))
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_fraction >= 0.30
    assert res.transition_swaps == 3
    assert len(res.selected) == 10
    assert len(res.by_cell[("naip", "agriculture")]) == 10


def test_repair_does_not_run_when_the_quota_is_already_met():
    cands, cover, scene = pool(20, transition=True)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_swaps == 0
    assert res.transition_fraction == 1.0


def test_a_residual_shortfall_is_reported_not_hidden():
    """No transition alternates exist, so the fraction stays 0 and the
    packaging shortfall report must say so."""
    cands, cover, scene = pool(20)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 10}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert res.transition_fraction == 0.0
    assert res.transition_swaps == 0


def test_a_swap_blocked_by_a_cap_is_rolled_back_exactly():
    """The one transition alternate shares a source tile that is already at
    its cap, so the swap must fail and the original crop must come back."""
    cands, cover, scene = pool(8)
    cands = [replace(c, tile_id="shared") for c in cands]
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i == 7))
    caps = replace(LOOSE, per_source_tile=4)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 4}),
                   family_shares=FAMILY_SHARES, caps=caps)
    assert len(res.selected) == 4
    assert res.transition_swaps == 1
    assert res.transition_fraction == pytest.approx(0.25)


def test_the_repair_never_changes_the_cell_counts():
    cands, cover, scene = merge(pool(20, family="agriculture"),
                                pool(20, family="forest"))
    for i, c in enumerate(cands):
        cover[c.crop_id] = Cov(is_transition=(i % 20) >= 10)
    res = allocate(cands, cover=cover, scene=scene,
                   quotas=quotas({("naip", "agriculture"): 6,
                                  ("naip", "forest"): 6}),
                   family_shares=FAMILY_SHARES, caps=LOOSE)
    assert len(res.by_cell[("naip", "agriculture")]) == 6
    assert len(res.by_cell[("naip", "forest")]) == 6
    assert res.transition_fraction >= 0.30
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: FAIL — `ImportError: cannot import name 'MIN_TRANSITION_FRACTION'`.

- [ ] **Step 3: Implement**

Add the constant next to `PILOT_TOTAL` in `data/aerial/corpus/allocate.py`:

```python
# Parent §7: >=30% of crops above the land-cover entropy threshold. The
# threshold itself is label_cover.TRANSITION_ENTROPY_BITS.
MIN_TRANSITION_FRACTION = Fraction(30, 100)
```

Add this method to `_Allocation`, after `transition_count`:

```python
    def run_entropy_repair(self, min_fraction: Fraction) -> int:
        """Design D6: swap low-entropy selected crops for high-entropy
        alternates WITHIN the same quota cell, so no other constraint moves.

        Unlike `fill`, this scans a cell's whole pool: `release` lowers cap
        counts, so a candidate a cap rejected earlier may now be admissible.
        A swap the caps refuse is rolled back exactly - the released crop is
        re-admitted before moving on.
        """
        total = len(self.selected)
        if total == 0:
            return 0
        need = -(-(min_fraction.numerator * total) // min_fraction.denominator)
        have = self.transition_count()
        swaps = 0
        for key in sorted(self.members):
            if have >= need:
                break
            chosen = set(self.members[key])
            outs = sorted((cid for cid in self.members[key]
                           if not self.cover[cid].is_transition),
                          key=lambda cid: (self.by_id[cid].quality_score, cid))
            ins = [c for c in self.by_cell.get(key, [])
                   if c.crop_id not in chosen and self.cover[c.crop_id].is_transition]
            for cid_out in outs:
                if have >= need or not ins:
                    break
                c_out = self.by_id[cid_out]
                self.ledger.release(c_out)
                placed = None
                for j, c_in in enumerate(ins):
                    if self.ledger.blocking_cap(c_in) is None:
                        self.ledger.admit(c_in)
                        placed = j
                        break
                if placed is None:
                    self.ledger.admit(c_out)  # exact rollback
                    continue
                c_in = ins.pop(placed)
                self.members[key][self.members[key].index(cid_out)] = c_in.crop_id
                del self.selected[cid_out]
                self.selected[c_in.crop_id] = key
                have += 1
                swaps += 1
        return swaps
```

Replace the body of `allocate` with:

```python
def allocate(candidates: Sequence, *, cover: Mapping, scene: Mapping,
             quotas: Sequence[QuotaCell], family_shares: Mapping[str, Fraction],
             caps: Caps | None = None, seed: str = "pilot-v1",
             min_transition_fraction: Fraction = MIN_TRANSITION_FRACTION
             ) -> AllocationResult:
    state = _Allocation(candidates, cover, scene, quotas, family_shares,
                        caps or Caps(), seed)
    state.run_fill()
    state.run_reapportion()
    swaps = state.run_entropy_repair(min_transition_fraction)
    return state.result(swaps)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_allocate.py -v`
Expected: PASS, 34 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `517 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/allocate.py data/aerial/tests/test_corpus_allocate.py
git commit -m "corpus: transition-entropy repair by in-cell swapping

Parent §7 wants >=30% of crops above the land-cover entropy threshold.
Design D6 makes it a post-fill repair so no other constraint moves: swaps
happen inside one quota cell, every candidate swap is cap-checked after the
release, and a refused swap is rolled back exactly. A residual below 30% is
left as a reported number, not repaired by relaxing a cap."
```

---

## Task 11: `splits.py` — 20 km block hash, the 10 km buffer, the eval cap

**Files:**
- Create: `data/aerial/corpus/splits.py`
- Test: `data/aerial/tests/test_corpus_splits.py`

**Interfaces:**
- Consumes: `proximity.SpatialIndex` (Task 2), `allocate.largest_remainder` (Task 7), the selected candidates from `allocate` (Task 9), families from `SceneLabel`, seasons from `season.season_table`.
- Produces: `SPLITS`, `SPLIT_WEIGHTS`, `EVAL_SPLITS`, `PILOT_EVAL_CAP = 600`, `BUFFER_M = 10_000.0`, `BALANCE_DIMENSIONS`, `MAX_BALANCE_TV`, `assign_split_block(split_block_id, *, seed) -> str`, `demote_blocks_to_cap(block_split, block_counts, *, cap, seed) -> (dict, dict)`, `buffer_discard(rows, *, radius_m) -> (dict, tuple)`, `min_inter_split_distance_m(rows, *, search_radius_m) -> float | None`, `marginal(rows, dim) -> dict`, `tv_distance(p, q) -> float`, `balance_report(rows, reference) -> dict`, `balanced_subsample(rows, *, cap, reference, seed) -> tuple[str, ...]`, `class SplitShortfall`, `class SplitResult`, `make_splits(candidates, *, families, seasons, cap, seed) -> SplitResult`.

Design D2 plus decisions S1, S2 and S3 from the head of this plan. Read them before implementing: the eval cap of 600, the crop-to-crop buffer and the whole-block demotion are each a deliberate departure from a literal reading of the parent, and each is argued.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_splits.py`:

```python
"""Geographically blocked splits, the 10 km buffer and the eval cap.

    python -m pytest data/aerial/tests/test_corpus_splits.py -v
"""
from __future__ import annotations

import math

import pytest

from data.aerial.corpus.splits import (
    BUFFER_M, MAX_BALANCE_TV, PILOT_EVAL_CAP, SPLIT_WEIGHTS,
    assign_split_block, balanced_subsample, buffer_discard, demote_blocks_to_cap,
    make_splits, marginal, min_inter_split_distance_m, tv_distance,
)
from data.aerial.tests.corpus_factory import make_pool

_M_PER_DEG = math.pi * 6_371_007.181 / 180.0


def test_weights_are_ninety_five_five():
    assert dict(SPLIT_WEIGHTS) == {"train": 90, "val": 5, "test": 5}


def test_the_pilot_eval_cap_is_six_hundred():
    """Decision S1: 3,000 / 250,000 = 1.2%, and 1.2% of 50,000 is 600."""
    assert PILOT_EVAL_CAP == 600


def test_block_assignment_is_deterministic_and_seed_sensitive():
    a = assign_split_block("blk:1:1", seed="one")
    assert a == assign_split_block("blk:1:1", seed="one")
    seeds = {assign_split_block("blk:1:1", seed=f"s{i}") for i in range(40)}
    assert len(seeds) > 1


def test_assignment_is_roughly_ninety_five_five():
    counts = {"train": 0, "val": 0, "test": 0}
    for i in range(4000):
        counts[assign_split_block(f"blk:{i}", seed="pilot-v1")] += 1
    assert 0.87 < counts["train"] / 4000 < 0.93
    assert 0.03 < counts["val"] / 4000 < 0.07
    assert 0.03 < counts["test"] / 4000 < 0.07


def test_whole_blocks_are_demoted_to_train_until_the_cap_fits():
    block_split = {"b1": "val", "b2": "val", "b3": "train"}
    counts = {"b1": 400, "b2": 400, "b3": 100}
    out, demoted = demote_blocks_to_cap(block_split, counts, cap=600, seed="s")
    kept = [b for b, s in out.items() if s == "val"]
    assert sum(counts[b] for b in kept) <= 600
    assert len(demoted) == 1
    assert out[list(demoted)[0]] == "train"


def test_nothing_is_demoted_when_the_split_already_fits():
    block_split = {"b1": "test", "b2": "train"}
    out, demoted = demote_blocks_to_cap(block_split, {"b1": 10, "b2": 5},
                                        cap=600, seed="s")
    assert demoted == {}
    assert out == block_split


def test_the_buffer_discards_the_training_crop_not_the_eval_crop():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 5_000.0 / _M_PER_DEG,
             "split": "val"}]
    kept, discarded = buffer_discard(rows)
    assert "v1" in kept
    assert "t1" not in kept
    assert discarded[0][0] == "t1"
    assert discarded[0][1].startswith("buffer_10km:val:")


def test_crops_beyond_the_buffer_all_survive():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 12_000.0 / _M_PER_DEG,
             "split": "val"}]
    kept, discarded = buffer_discard(rows)
    assert set(kept) == {"t1", "v1"}
    assert discarded == ()


def test_same_split_neighbours_are_never_discarded():
    rows = [{"crop_id": f"t{i}", "lon": 15.0 + i * 0.001, "lat": 46.0,
             "split": "train"} for i in range(5)]
    kept, discarded = buffer_discard(rows)
    assert len(kept) == 5
    assert discarded == ()


def test_the_measured_minimum_cross_split_distance_respects_the_buffer():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 15.0, "lat": 46.0 + 12_000.0 / _M_PER_DEG,
             "split": "val"}]
    d = min_inter_split_distance_m(rows)
    assert d == pytest.approx(12_000.0, rel=1e-3)
    assert d >= BUFFER_M


def test_the_measured_minimum_is_none_when_nothing_is_near():
    rows = [{"crop_id": "t1", "lon": 15.0, "lat": 46.0, "split": "train"},
            {"crop_id": "v1", "lon": 25.0, "lat": 46.0, "split": "val"}]
    assert min_inter_split_distance_m(rows) is None


def test_total_variation_is_zero_for_identical_marginals():
    rows = [{"block": "naip"}, {"block": "eu_rest"}]
    assert tv_distance(marginal(rows, "block"), marginal(rows, "block")) == 0.0


def test_total_variation_is_one_for_disjoint_marginals():
    a = marginal([{"block": "naip"}], "block")
    b = marginal([{"block": "eu_rest"}], "block")
    assert tv_distance(a, b) == pytest.approx(1.0)


def test_balanced_subsample_matches_the_reference_block_family_marginal():
    rows = []
    for block, n in (("naip", 70), ("eu_rest", 30)):
        for i in range(n):
            rows.append({"crop_id": f"{block}_{i}", "block": block,
                         "family": "agriculture", "season": "summer",
                         "provider": f"p{i % 3}", "admin_region": f"R{i % 4}"})
    picked = balanced_subsample(rows, cap=20, reference=rows)
    chosen = [r for r in rows if r["crop_id"] in set(picked)]
    assert len(picked) == 20
    assert tv_distance(marginal(chosen, "block"), marginal(rows, "block")) < 0.05


def test_balanced_subsample_returns_everything_below_the_cap():
    rows = [{"crop_id": "a", "block": "naip", "family": "forest",
             "season": "summer", "provider": "p", "admin_region": "R"}]
    assert balanced_subsample(rows, cap=10, reference=rows) == ("a",)


def test_balanced_subsample_spreads_providers_inside_a_cell():
    rows = []
    for i in range(30):
        rows.append({"crop_id": f"c{i:02d}", "block": "naip", "family": "forest",
                     "season": "summer", "provider": "big" if i < 25 else "small",
                     "admin_region": "R0"})
    picked = set(balanced_subsample(rows, cap=6, reference=rows))
    chosen = [r for r in rows if r["crop_id"] in picked]
    assert sum(1 for r in chosen if r["provider"] == "small") >= 2


def test_make_splits_assigns_every_surviving_crop_exactly_once():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    assert set(res.assignment) | {cid for cid, _ in res.discarded} == \
        {c.crop_id for c in cands}
    assert sum(res.counts.values()) == len(res.assignment)


def test_make_splits_never_leaves_two_splits_within_ten_kilometres():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    d = res.min_inter_split_distance_m
    assert d is None or d >= BUFFER_M


def test_make_splits_caps_the_eval_splits_and_reports_an_undersized_one():
    cands = make_pool(120, block="naip", step=25_000.0, per_row=12)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=2)
    assert res.counts["val"] <= 2
    assert res.counts["test"] <= 2
    kinds = {(s.kind, s.split) for s in res.shortfalls}
    for split in ("val", "test"):
        if res.counts[split] < 2:
            assert ("eval_split_undersized", split) in kinds


def test_make_splits_is_deterministic():
    cands = make_pool(60, block="naip", step=25_000.0, per_row=6)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    kw = dict(families=families, seasons=seasons, cap=10)
    a = make_splits(cands, **kw)
    b = make_splits(cands, **kw)
    assert a.assignment == b.assignment
    assert a.discarded == b.discarded


def test_balance_is_reported_per_split_on_every_dimension():
    cands = make_pool(60, block="naip", step=25_000.0, per_row=6)
    families = {c.crop_id: "agriculture" for c in cands}
    seasons = {c.crop_id: "summer" for c in cands}
    res = make_splits(cands, families=families, seasons=seasons, cap=10)
    for split, dims in res.balance.items():
        assert set(dims) == {"block", "family", "season", "provider",
                             "admin_region"}
        assert all(0.0 <= v <= 1.0 for v in dims.values())
    assert MAX_BALANCE_TV == 0.10
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_splits.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.splits'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/splits.py`:

```python
"""Geographically blocked splits (design D2, parent §10).

Blocks of 20 km are assigned train/val/test by a deterministic hash weighted
90/5/5, so the split is reproducible from the block id with no stored table.

Three decisions this module records, all argued in the plan:

S1  val and test are capped at 600 crops each for the 50,000-crop pilot -
    the parent's 3,000 is 1.2% of 250,000, and 1.2% of 50,000 is 600. At
    50,000 a 3,000 cap could never bind (5% of 50,000 is 2,500), so the
    parent's "surplus goes to train" rule would silently stop meaning
    anything.
S2  the 10 km buffer is enforced between CROPS, by exact great-circle
    distance, not between block polygons. It needs no knowledge of the
    split-block id format, it is at least as strong wherever crops exist,
    and it yields an auditable measured minimum for the split manifest.
S3  eval-cap surplus is returned to train at WHOLE-BLOCK granularity. Moving
    individual crops would put train crops inside a val block and reintroduce
    exactly the leakage parent §10 forbids; crops dropped by the final
    balanced subsample are dropped, not moved, and counted.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import Mapping, Sequence

from data.aerial.corpus.allocate import largest_remainder
from data.aerial.corpus.proximity import SpatialIndex, haversine_m

SPLITS = ("train", "val", "test")
SPLIT_WEIGHTS: Mapping[str, int] = MappingProxyType({"train": 90, "val": 5, "test": 5})
EVAL_SPLITS = ("val", "test")
PILOT_EVAL_CAP = 600
BUFFER_M = 10_000.0
DEFAULT_SEED = "pilot-v1"
BALANCE_DIMENSIONS = ("block", "family", "season", "provider", "admin_region")
MAX_BALANCE_TV = 0.10
# Priority when two crops of different splits are within the buffer: keep the
# scarce evaluation crop, discard the abundant training one.
_KEEP_PRIORITY = {"test": 0, "val": 1, "train": 2}


def _hash_int(seed: str, key: str) -> int:
    return int.from_bytes(
        hashlib.blake2b(f"{seed}|{key}".encode(), digest_size=8).digest(), "big")


def assign_split_block(split_block_id: str, *, seed: str = DEFAULT_SEED) -> str:
    bucket = _hash_int(seed, split_block_id) % 100
    if bucket < SPLIT_WEIGHTS["train"]:
        return "train"
    if bucket < SPLIT_WEIGHTS["train"] + SPLIT_WEIGHTS["val"]:
        return "val"
    return "test"


def demote_blocks_to_cap(block_split, block_counts, *, cap, seed=DEFAULT_SEED):
    """Return (assignment, demoted). Whole blocks move to train, first-fit in a
    deterministic hash order, until the split fits under `cap`."""
    out = dict(block_split)
    demoted: dict[str, str] = {}
    for split in EVAL_SPLITS:
        blocks = sorted((b for b, s in block_split.items() if s == split),
                        key=lambda b: (_hash_int(seed, b), b))
        kept = 0
        for b in blocks:
            n = block_counts.get(b, 0)
            if kept + n <= cap:
                kept += n
            else:
                out[b] = "train"
                demoted[b] = split
    return out, demoted


def buffer_discard(rows, *, radius_m: float = BUFFER_M):
    """Discard any crop within `radius_m` of a kept crop in another split.

    Crops are considered test first, then val, then train, so the buffer is
    paid for out of the abundant split.
    """
    index = SpatialIndex(radius_m)
    kept: dict[str, str] = {}
    discarded: list[tuple[str, str]] = []
    ordered = sorted(rows, key=lambda r: (_KEEP_PRIORITY[r["split"]], r["crop_id"]))
    for r in ordered:
        lon, lat = r["lon"], r["lat"]
        clash = index.any_within(lon, lat, accept=lambda k: kept[k] != r["split"])
        if clash is not None:
            discarded.append((r["crop_id"],
                              f"buffer_10km:{kept[clash]}:{clash}"))
            continue
        index.add(r["crop_id"], lon, lat)
        kept[r["crop_id"]] = r["split"]
    return kept, tuple(sorted(discarded))


def min_inter_split_distance_m(rows, *, search_radius_m: float = 2 * BUFFER_M):
    """The smallest measured distance between two crops in different splits,
    or None when no such pair exists inside `search_radius_m`."""
    index = SpatialIndex(search_radius_m)
    split_of = {r["crop_id"]: r["split"] for r in rows}
    best = None
    for r in sorted(rows, key=lambda r: r["crop_id"]):
        for key, dist in index.neighbours(r["lon"], r["lat"]):
            if split_of[key] != r["split"] and (best is None or dist < best):
                best = dist
        index.add(r["crop_id"], r["lon"], r["lat"])
    return best


def marginal(rows, dim: str) -> dict[str, float]:
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r[dim]] += 1
    total = sum(counts.values())
    return {k: v / total for k, v in counts.items()} if total else {}


def tv_distance(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    keys = set(p) | set(q)
    return 0.5 * sum(abs(p.get(k, 0.0) - q.get(k, 0.0)) for k in keys)


def balance_report(rows, reference) -> dict[str, float]:
    return {dim: tv_distance(marginal(rows, dim), marginal(reference, dim))
            for dim in BALANCE_DIMENSIONS}


def balanced_subsample(rows, *, cap: int, reference, seed: str = DEFAULT_SEED):
    """Pick at most `cap` crops whose block x family marginal matches the
    reference corpus, spreading provider, region and season inside each cell."""
    if len(rows) <= cap:
        return tuple(sorted(r["crop_id"] for r in rows))
    by_cell: dict[tuple[str, str], list] = defaultdict(list)
    for r in rows:
        by_cell[(r["block"], r["family"])].append(r)
    ref_counts: dict[str, int] = defaultdict(int)
    for r in reference:
        ref_counts[f"{r['block']}|{r['family']}"] += 1
    weights = {f"{b}|{f}": Fraction(max(ref_counts[f"{b}|{f}"], 0), 1)
               for (b, f) in by_cell}
    if sum(weights.values()) <= 0:
        weights = {k: Fraction(1) for k in weights}
    want = largest_remainder(cap, weights)

    picked: list[str] = []
    leftover: list[str] = []
    for (block, family), members in sorted(by_cell.items()):
        n = min(want[f"{block}|{family}"], len(members))
        groups: dict[tuple, list] = defaultdict(list)
        for r in members:
            groups[(r["provider"], r["admin_region"], r["season"])].append(r)
        ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        queues = [sorted(v, key=lambda r: (_hash_int(seed, r["crop_id"]),
                                           r["crop_id"]))
                  for _, v in ordered]
        cell_pick: list[str] = []
        while len(cell_pick) < n and any(queues):
            for q in queues:
                if not q or len(cell_pick) >= n:
                    continue
                cell_pick.append(q.pop(0)["crop_id"])
        picked.extend(cell_pick)
        leftover.extend(r["crop_id"] for q in queues for r in q)

    if len(picked) < cap:
        extra = sorted(leftover, key=lambda cid: (_hash_int(seed, cid), cid))
        picked.extend(extra[:cap - len(picked)])
    return tuple(sorted(picked))


@dataclass(frozen=True)
class SplitShortfall:
    kind: str
    split: str | None
    dimension: str | None
    target: int | float
    actual: int | float
    description: str


@dataclass(frozen=True)
class SplitResult:
    assignment: Mapping[str, str]
    discarded: tuple[tuple[str, str], ...]
    block_split: Mapping[str, str]
    demoted_blocks: Mapping[str, str]
    counts: Mapping[str, int]
    min_inter_split_distance_m: float | None
    balance: Mapping[str, Mapping[str, float]]
    shortfalls: tuple[SplitShortfall, ...]
    eval_cap: int
    seed: str


def make_splits(candidates: Sequence, *, families: Mapping[str, str],
                seasons: Mapping[str, str], cap: int = PILOT_EVAL_CAP,
                seed: str = DEFAULT_SEED) -> SplitResult:
    rows = []
    for c in candidates:
        lon, lat = c.centroid_lonlat
        rows.append({"crop_id": c.crop_id, "lon": lon, "lat": lat,
                     "block": c.block, "family": families[c.crop_id],
                     "season": seasons[c.crop_id], "provider": c.provider,
                     "admin_region": c.admin_region,
                     "split_block_id": c.split_block_id})

    block_split = {r["split_block_id"]: assign_split_block(r["split_block_id"],
                                                           seed=seed)
                   for r in rows}
    block_counts: dict[str, int] = defaultdict(int)
    for r in rows:
        block_counts[r["split_block_id"]] += 1
    block_split, demoted = demote_blocks_to_cap(block_split, block_counts,
                                                cap=cap, seed=seed)
    for r in rows:
        r["split"] = block_split[r["split_block_id"]]

    kept, discarded = buffer_discard(rows)
    rows = [r for r in rows if r["crop_id"] in kept]

    discarded = list(discarded)
    for split in EVAL_SPLITS:
        members = [r for r in rows if r["split"] == split]
        if len(members) <= cap:
            continue
        keep_ids = set(balanced_subsample(members, cap=cap, reference=rows, seed=seed))
        for r in members:
            if r["crop_id"] not in keep_ids:
                discarded.append((r["crop_id"], "eval_cap_drop"))
        rows = [r for r in rows
                if r["split"] != split or r["crop_id"] in keep_ids]

    assignment = {r["crop_id"]: r["split"] for r in rows}
    counts = {s: sum(1 for v in assignment.values() if v == s) for s in SPLITS}
    balance = {s: balance_report([r for r in rows if r["split"] == s], rows)
               for s in SPLITS if counts[s]}

    shortfalls: list[SplitShortfall] = []
    for split in EVAL_SPLITS:
        if counts[split] < cap:
            shortfalls.append(SplitShortfall(
                kind="eval_split_undersized", split=split, dimension=None,
                target=cap, actual=counts[split],
                description=(f"{split} holds {counts[split]} crops against the "
                             f"pilot cap of {cap}; the 90/5/5 block hash and the "
                             f"10 km buffer did not leave enough blocks")))
    for split, dims in balance.items():
        for dim, tv in dims.items():
            if tv > MAX_BALANCE_TV:
                shortfalls.append(SplitShortfall(
                    kind="split_balance", split=split, dimension=dim,
                    target=MAX_BALANCE_TV, actual=tv,
                    description=(f"{split} differs from the corpus by total "
                                 f"variation {tv:.3f} on {dim}; parent §10 asks "
                                 f"for region/scene/season/provider balance "
                                 f"within each split")))

    return SplitResult(
        assignment=assignment, discarded=tuple(sorted(discarded)),
        block_split=block_split, demoted_blocks=demoted, counts=counts,
        min_inter_split_distance_m=min_inter_split_distance_m(rows),
        balance=balance, shortfalls=tuple(shortfalls), eval_cap=cap, seed=seed)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_splits.py -v`
Expected: PASS, 21 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `538 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/splits.py data/aerial/tests/test_corpus_splits.py
git commit -m "corpus: 90/5/5 block splits, 10 km buffer, 600-crop eval cap

Decision S1: the parent's 3,000-crop eval cap is 1.2% of 250,000, and 1.2%
of 50,000 is 600. A 3,000 cap could never bind at pilot scale (5% of 50,000
is 2,500), which would silently retire the parent's surplus-to-train rule.
S2: the buffer is enforced between crops by exact great-circle distance, so
it needs no knowledge of the split-block id format and yields a measured
minimum the split manifest reports. S3: surplus returns to train whole
blocks at a time, because moving single crops would put train crops inside
an eval block."
```

---

## Task 12: `ccr.py` — the `ccr_v1` structured concept record

**Files:**
- Create: `data/aerial/corpus/ccr.py`
- Test: `data/aerial/tests/test_corpus_ccr.py`

**Interfaces:**
- Consumes: `CoverLabel` (Task 3), `SceneLabel` (Task 5), the season string (Task 6), `CropCandidate`.
- Produces: `CCR_VERSION = "ccr_v1"`, `CANONICAL_GSD_M = 1.0`, `SLOT_FIELDS`, `METADATA_FIELDS`, `class CcrField(value, provenance, confidence)`, `build_ccr(candidate, cover, scene, season) -> dict`, `ccr_to_json(record) -> str`, `class CcrGap(field, reason, count, description)`, `ccr_gaps(records) -> tuple[CcrGap, ...]`.

Parent §11's first bullet is the whole point: **metadata is not caption content.** The record has two sections that share no field name, and a test asserts no metadata value appears anywhere in the slots. No VLM, no object counts — every slot value is a string, a boolean, a tuple of strings, or `None`.

Three slots the pilot cannot measure become gaps rather than guesses (design §7.5): `material_adjectives` (no label source in V1), `snow` (parent §11 wants Sentinel-2 SCL; parent §13 excludes S2, so WorldCover's *permanent* snow-and-ice class is recorded under its own provenance and never presented as a per-date observation), and `terrain` relief (no DEM).

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_ccr.py`:

```python
"""The ccr_v1 structured concept record (parent §11).

    python -m pytest data/aerial/tests/test_corpus_ccr.py -v
"""
from __future__ import annotations

import json
from datetime import date

from data.aerial.corpus.ccr import (
    CCR_VERSION, METADATA_FIELDS, SLOT_FIELDS, build_ccr, ccr_gaps, ccr_to_json,
)
from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import SceneLabel
from data.aerial.tests.corpus_factory import make_candidate


def cover(props, version="v200-2021"):
    return CoverLabel(crop_id="c", proportions=tuple(sorted(props.items())),
                      entropy_bits=1.2, is_transition=True, covered_fraction=1.0,
                      worldcover_version=version, worldcover_keys=("k",),
                      usable=True)


def scene(primary="agriculture", disputed=False, secondary=("forest",)):
    return SceneLabel(crop_id="c", primary_family=None if disputed else primary,
                      disputed=disputed,
                      dispute_reason="worldcover_inconsistent:x" if disputed else None,
                      top1_family=primary, top1_posterior=0.71,
                      posterior=((primary, 0.71), ("forest", 0.19)),
                      secondary_families=tuple(secondary),
                      model_id="chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt",
                      table_version="scene_families_v1")


def test_the_record_declares_its_version_and_both_sections():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7, "built_up": 0.1}),
                    scene(), "summer")
    assert rec["version"] == CCR_VERSION == "ccr_v1"
    assert set(rec["slots"]) == set(SLOT_FIELDS)
    assert set(rec["metadata"]) == set(METADATA_FIELDS)


def test_metadata_is_not_caption_content():
    """Parent §11's first bullet. The two sections share no field name."""
    assert set(SLOT_FIELDS) & set(METADATA_FIELDS) == set()


def test_no_metadata_value_leaks_into_a_slot():
    c = make_candidate(provider="swisstopo", block="si_neighbours",
                       native_gsd_m=0.1)
    rec = build_ccr(c, cover({"cropland": 0.7, "built_up": 0.1}), scene(), "summer")
    blob = json.dumps(rec["slots"])
    assert "swisstopo" not in blob
    assert "si_neighbours" not in blob
    assert "0.1" not in blob
    assert "summer" not in blob


def test_no_slot_carries_a_count():
    """Parent §11: no object counts. Every slot value is a string, a boolean,
    a tuple of strings, or None."""
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7, "built_up": 0.1}),
                    scene(), "summer")
    for name, field in rec["slots"].items():
        value = field["value"]
        assert value is None or isinstance(value, (str, bool, tuple, list)), name
        if isinstance(value, (tuple, list)):
            assert all(isinstance(v, str) for v in value), name


def test_every_field_carries_its_own_provenance():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}), scene(), "summer")
    for section in ("slots", "metadata"):
        for name, field in rec[section].items():
            assert field["provenance"], f"{section}.{name}"


def test_the_family_provenance_names_both_sources_when_they_agree():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}), scene(), "summer")
    assert rec["slots"]["scene_family"]["value"] == "agriculture"
    assert rec["slots"]["scene_family"]["provenance"] == \
        "remoteclip+worldcover_v200-2021"
    assert rec["slots"]["scene_family"]["confidence"] == 0.71


def test_a_disputed_crop_has_no_family_and_says_so():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.7}),
                    scene(disputed=True), "summer")
    assert rec["slots"]["scene_family"]["value"] is None
    assert rec["slots"]["scene_family"]["provenance"] == "disputed"
    assert "confidence" not in rec["slots"]["scene_family"]


def test_settlement_density_is_binned_from_measured_built_up():
    for built, expected in ((0.02, "rural"), (0.20, "low_density"),
                            (0.70, "dense")):
        rec = build_ccr(make_candidate(),
                        cover({"built_up": built, "cropland": 1 - built}),
                        scene(), "summer")
        assert rec["slots"]["settlement_density"]["value"] == expected


def test_land_cover_nouns_are_coarse_and_uncounted():
    rec = build_ccr(make_candidate(),
                    cover({"tree_cover": 0.6, "grassland": 0.15,
                           "built_up": 0.05, "cropland": 0.2}),
                    scene(), "summer")
    assert rec["slots"]["land_cover_nouns"]["value"] == (
        "cropland:present", "grassland:present", "tree_cover:dominant")


def test_phenology_follows_the_season_and_stays_unknown_when_it_is():
    for season, expected in (("summer", "leaf_on"), ("winter", "leaf_off"),
                             ("spring", "transitional"), ("unknown", "unknown")):
        rec = build_ccr(make_candidate(), cover({"tree_cover": 0.9}), scene(),
                        season)
        assert rec["slots"]["phenology_state"]["value"] == expected
        assert rec["slots"]["phenology_state"]["provenance"] == "season_derived"


def test_material_adjectives_are_empty_and_marked_unavailable():
    rec = build_ccr(make_candidate(), cover({"tree_cover": 0.9}), scene(), "summer")
    assert rec["slots"]["material_adjectives"]["value"] == ()
    assert rec["slots"]["material_adjectives"]["provenance"] == "unavailable_v1"


def test_the_snow_flag_declares_that_it_is_not_a_per_date_observation():
    rec = build_ccr(make_candidate(),
                    cover({"snow_and_ice": 0.3, "bare_sparse_vegetation": 0.7}),
                    scene(), "summer")
    assert rec["slots"]["snow"]["value"] is True
    assert rec["slots"]["snow"]["provenance"] == "worldcover_permanent_snow_ice"


def test_terrain_comes_from_land_cover_only():
    rec = build_ccr(make_candidate(),
                    cover({"bare_sparse_vegetation": 0.6, "grassland": 0.4}),
                    scene(), "summer")
    assert rec["slots"]["terrain"]["value"] == "mountain_bare_rock"


def test_vegetation_subtype_is_the_coarsened_argmax():
    rec = build_ccr(make_candidate(),
                    cover({"cropland": 0.6, "tree_cover": 0.3}), scene(), "summer")
    assert rec["slots"]["vegetation_subtype"]["value"] == "cropland"
    assert rec["slots"]["crop_cultivated"]["value"] is True


def test_metadata_carries_the_gsd_triple_and_the_style_token():
    c = make_candidate(native_gsd_m=0.6, delivered_gsd_m=0.6, provider="usda",
                       block="naip", acquired_start=date(2022, 7, 14),
                       acquired_end=date(2022, 7, 14))
    rec = build_ccr(c, cover({"cropland": 0.9}), scene(), "summer")
    md = rec["metadata"]
    assert md["native_gsd_m"]["value"] == 0.6
    assert md["effective_gsd_m"]["value"] == 1.0
    assert md["style_provider"]["value"] == "usda"
    assert md["region_block"]["value"] == "naip"
    assert md["season"]["value"] == "summer"
    assert md["acquired_start"]["value"] == "2022-07-14"


def test_the_json_form_is_stable_and_sorted():
    rec = build_ccr(make_candidate(), cover({"cropland": 0.9}), scene(), "summer")
    a, b = ccr_to_json(rec), ccr_to_json(rec)
    assert a == b
    assert json.loads(a)["version"] == "ccr_v1"


def test_the_unmeasurable_slots_are_reported_as_gaps():
    recs = [build_ccr(make_candidate(), cover({"cropland": 0.9}), scene(), "summer")]
    gaps = {g.field: g for g in ccr_gaps(recs)}
    assert set(gaps) == {"material_adjectives", "snow", "terrain"}
    assert gaps["snow"].reason == "scl_unavailable"
    assert gaps["material_adjectives"].count == 1
    assert "DEM" in gaps["terrain"].description
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_ccr.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.ccr'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/ccr.py`:

```python
"""The `ccr_v1` structured concept record (parent §11).

Parent §11, first bullet, is the rule this module exists to enforce:

    METADATA IS NOT CAPTION CONTENT.

GSD, season/date, style/provider and region block move OUT of the caption and
into this record's `metadata` section, which the numeric metadata MLP reads.
The `slots` section is caption content and nothing else. The two sections
share no field name, and a test asserts no metadata value leaks into a slot.

Also per parent §11: no VLM anywhere, and no object counts - every slot value
is a string, a boolean, or a tuple of strings, never a number.

The record is stored per crop REGARDLESS OF RENDERER so captions can be
changed without re-ingestion, and every field carries its own provenance so a
later, better label source can supersede exactly the fields it improves.

Three slots the pilot cannot measure are recorded as gaps, not guessed
(design §7.5: a statistic the pilot cannot produce is a shortfall):

  * `material_adjectives` - no material labels exist in V1.
  * `snow` - parent §11 wants it from Sentinel-2 SCL, and parent §13 excludes
    S2 from this corpus. WorldCover's class 70 is PERMANENT snow and ice on an
    annual composite, not snow on the day of the flight, so it is recorded
    under its own provenance and never presented as a per-date snow flag.
  * `terrain` relief - there is no DEM in the pilot, so terrain is derived
    from land cover only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Mapping, Sequence

CCR_VERSION = "ccr_v1"
CANONICAL_GSD_M = 1.0

SLOT_FIELDS = ("scene_family", "secondary_families", "settlement_density",
               "terrain", "land_cover_nouns", "material_adjectives",
               "phenology_state", "vegetation_subtype", "crop_cultivated",
               "snow")
METADATA_FIELDS = ("native_gsd_m", "delivered_gsd_m", "effective_gsd_m",
                   "season", "acquired_start", "acquired_end",
                   "acquired_precision", "style_provider", "region_block",
                   "admin_region")

# Settlement density, 3 bins on measured built-up proportion (parent §11).
DENSITY_BINS = (("rural", 0.10), ("low_density", 0.35), ("dense", 1.01))
DOMINANT_PROPORTION = 0.35
PRESENT_PROPORTION = 0.10
CULTIVATED_PROPORTION = 0.20
SNOW_PROPORTION = 0.05
BARREN = ("bare_sparse_vegetation", "snow_and_ice", "moss_and_lichen")
WATERY = ("permanent_water", "herbaceous_wetland", "mangroves")
VEGETATED = ("tree_cover", "shrubland", "grassland", "cropland")
_PHENOLOGY = {"summer": "leaf_on", "winter": "leaf_off",
              "spring": "transitional", "autumn": "transitional",
              "unknown": "unknown"}


@dataclass(frozen=True)
class CcrField:
    value: object
    provenance: str
    confidence: float | None = None

    def as_dict(self) -> dict:
        out = {"value": self.value, "provenance": self.provenance}
        if self.confidence is not None:
            out["confidence"] = round(float(self.confidence), 6)
        return out


def _density(built: float) -> str:
    for name, upper in DENSITY_BINS:
        if built < upper:
            return name
    return DENSITY_BINS[-1][0]


def _terrain(cover) -> str:
    if cover.group_proportion(BARREN) >= 0.25:
        return "mountain_bare_rock"
    if cover.group_proportion(WATERY) >= 0.30:
        return "water_dominated"
    if cover.group_proportion(VEGETATED) >= 0.50:
        return "vegetated"
    return "mixed"


def _nouns(cover) -> tuple[str, ...]:
    out = []
    for name, p in cover.proportions:
        if p >= DOMINANT_PROPORTION:
            out.append(f"{name}:dominant")
        elif p >= PRESENT_PROPORTION:
            out.append(f"{name}:present")
    return tuple(sorted(out))


def _vegetation_subtype(cover) -> str:
    options = {"forest": cover.group_proportion(("tree_cover", "shrubland")),
               "grassland": cover.proportion("grassland"),
               "cropland": cover.proportion("cropland")}
    best = max(sorted(options), key=lambda k: (options[k], k))
    return best if options[best] >= PRESENT_PROPORTION else "none"


def build_ccr(candidate, cover, scene, season: str) -> dict:
    built = cover.proportion("built_up")
    scene_prov = ("remoteclip+worldcover_" + cover.worldcover_version
                  if not scene.disputed else "disputed")
    slots = {
        "scene_family": CcrField(scene.primary_family, scene_prov,
                                 None if scene.disputed else scene.top1_posterior),
        "secondary_families": CcrField(tuple(scene.secondary_families),
                                       "remoteclip"),
        "settlement_density": CcrField(_density(built),
                                       "worldcover_" + cover.worldcover_version),
        "terrain": CcrField(_terrain(cover),
                            "worldcover_" + cover.worldcover_version),
        "land_cover_nouns": CcrField(_nouns(cover),
                                     "worldcover_" + cover.worldcover_version),
        "material_adjectives": CcrField((), "unavailable_v1"),
        "phenology_state": CcrField(_PHENOLOGY[season], "season_derived"),
        "vegetation_subtype": CcrField(_vegetation_subtype(cover),
                                       "worldcover_" + cover.worldcover_version),
        "crop_cultivated": CcrField(
            cover.proportion("cropland") >= CULTIVATED_PROPORTION,
            "worldcover_" + cover.worldcover_version),
        "snow": CcrField(cover.proportion("snow_and_ice") >= SNOW_PROPORTION,
                         "worldcover_permanent_snow_ice"),
    }
    metadata = {
        "native_gsd_m": CcrField(candidate.native_gsd_m, "registry"),
        "delivered_gsd_m": CcrField(candidate.delivered_gsd_m, "route"),
        "effective_gsd_m": CcrField(CANONICAL_GSD_M, "canonical_grid"),
        "season": CcrField(season, "acquisition"),
        "acquired_start": CcrField(
            candidate.acquired_start.isoformat() if candidate.acquired_start else None,
            "acquisition"),
        "acquired_end": CcrField(
            candidate.acquired_end.isoformat() if candidate.acquired_end else None,
            "acquisition"),
        "acquired_precision": CcrField(candidate.acquired_precision, "acquisition"),
        "style_provider": CcrField(candidate.provider, "registry"),
        "region_block": CcrField(candidate.block, "registry"),
        "admin_region": CcrField(candidate.admin_region, "registry"),
    }
    return {"version": CCR_VERSION, "crop_id": candidate.crop_id,
            "slots": {k: v.as_dict() for k, v in slots.items()},
            "metadata": {k: v.as_dict() for k, v in metadata.items()}}


def ccr_to_json(record: Mapping) -> str:
    def default(o):
        if isinstance(o, tuple):
            return list(o)
        raise TypeError(type(o))
    return json.dumps(record, sort_keys=True, default=default)


@dataclass(frozen=True)
class CcrGap:
    field: str
    reason: str
    count: int
    description: str


def ccr_gaps(records: Sequence[Mapping]) -> tuple[CcrGap, ...]:
    n = len(records)
    return (
        CcrGap("material_adjectives", "no_label_source", n,
               "Parent §11 admits material adjectives only where labels support "
               "them. No material label source exists in V1, so the slot is "
               "empty for every crop rather than invented."),
        CcrGap("snow", "scl_unavailable", n,
               "Parent §11 derives the snow flag from Sentinel-2 SCL; parent §13 "
               "excludes S2 from this corpus. The recorded flag comes from "
               "WorldCover's PERMANENT snow-and-ice class on an annual "
               "composite, and is not a per-date snow observation."),
        CcrGap("terrain", "no_dem", n,
               "Terrain is derived from land cover only. No DEM is ingested in "
               "the pilot, so relief (slope, ruggedness) is not represented."),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_ccr.py -v`
Expected: PASS, 17 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `555 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/ccr.py data/aerial/tests/test_corpus_ccr.py
git commit -m "corpus: ccr_v1 concept record with per-field provenance

Parent §11: metadata is NOT caption content. The record's slots and
metadata sections share no field name and a test proves no provider, GSD,
region or date string reaches a slot. No VLM, no object counts. The three
slots the pilot cannot measure - material adjectives, per-date snow, DEM
relief - are recorded as gaps with their reasons, not guessed."
```

---

## Task 13: `package.py` part 1 — the second gate call, shards, Parquet

**Files:**
- Create: `data/aerial/corpus/package.py`
- Test: `data/aerial/tests/test_corpus_package.py`

**Interfaces:**
- Consumes: `data.aerial.gate.{DEFAULT_USES, release_ready}`, `data.aerial.sources.stores.LicenceStore`, `data.aerial.probe.runner.ProbeStore`, `allocate.CAP_NAMES`, `ccr.{CANONICAL_GSD_M, ccr_gaps, ccr_to_json}`, `label_cover.{MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS}`, `splits.{BUFFER_M, MAX_BALANCE_TV}`.
- Produces: `SHARD_SIZE = 2_000`, `SHARD_NAME`, `class PackagingRefused(RuntimeError)`, `class ShardRecord(name, crop_ids, sha256, bytes)`, `refetch_record(candidate) -> dict`, `build_rows(candidates, *, cover, scene, seasons, splits, ccr) -> list[dict]`, `verify_release_ready(registry, probe_store, rows, *, uses) -> dict`, `write_shards(rows, out_dir, *, crops_root, shard_size) -> tuple[ShardRecord, ...]`, `write_metadata_table(rows, path) -> Path`.

Design §5 invariant 1: **the gate is called again here.** A licence snapshot can change between pool construction and packaging, and a test proves the second call catches a right that flipped to `deny`. Invariant 4: a crop with no re-fetch record is refused, not shipped degraded.

Shards are byte-reproducible: fixed member order, `mtime`, `mode`, uid/gid and USTAR format. Without that, "same candidate table + same seed ⇒ same corpus" would be unverifiable at the artefact level.

- [ ] **Step 1: Write the failing test**

Create `data/aerial/tests/test_corpus_package.py`:

```python
"""Packaging: shards, Parquet, manifests, the second gate call, dataset card.

    python -m pytest data/aerial/tests/test_corpus_package.py -v
"""
from __future__ import annotations

import hashlib
import json
import tarfile
from datetime import date
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from PIL import Image

from data.aerial.corpus.allocate import allocate, quota_table
from data.aerial.corpus.ccr import build_ccr
from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import SceneLabel, load_family_table
from data.aerial.corpus.package import (
    PackagingRefused, build_rows, refetch_record, verify_release_ready,
    write_metadata_table, write_shards,
)
from data.aerial.corpus.season import season_shortfalls, season_table
from data.aerial.corpus.splits import make_splits
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source, StratificationSource,
)
from data.aerial.sources.stores import LicenceStore
from data.aerial.tests.corpus_factory import make_pool

MODEL_ID = "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
TABLE = load_family_table()


# --- fixtures ----------------------------------------------------------
def _rights(**overrides):
    r = {name: {"decision": "allow", "evidence": ["ev_x"],
                "reviewed_on": "2026-07-29"} for name in RIGHTS}
    r["redistribute_weights"] = {"decision": "unknown"}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r.update(overrides)
    return r


def _registry(rights=None):
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "© Test Provider"},
                  rights=rights or _rights())
    route = AccessRoute(id="pc_blob", rendered=False,
                        verification="verified_2026-07-29", delivered_gsd_m=0.6,
                        discovery={"driver": "stac", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "cog"})
    product = Product(id="naip_60cm", geometry="ortho",
                      native_gsd_m={"min": 0.6, "max": 0.6},
                      bands=["R", "G", "B"], bit_depth=8,
                      compression={"codec": "deflate", "lossy": False},
                      licence="lic@2026-07-29",
                      acquisition={"level": "tile", "precision": "day",
                                   "provenance": "stac_item"},
                      training_suitability={"rating": "preferred",
                                            "reasons": ["anchor"]},
                      access_routes=[route])
    strat = StratificationSource(
        id="esa_worldcover", name="ESA WorldCover", gsd_m=10.0,
        licence="lic@2026-07-29", endpoint="s3://esa-worldcover",
        versions=["v200-2021"],
        attribution_string="© ESA WorldCover project 2021")
    return Registry(licences={"lic": lic},
                    sources=[Source(id="us_naip", name="NAIP", block="naip",
                                    countries=["US"], products=[product])],
                    stratification_sources=[strat])


@pytest.fixture()
def probe_store(tmp_path):
    store = ProbeStore(tmp_path / "probes")
    store.write(ProbeRecord(
        run_id="run_1", source_id="us_naip", product_id="naip_60cm",
        route_id="pc_blob", started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


@pytest.fixture()
def licence_store(tmp_path):
    root = tmp_path / "licences"
    root.mkdir()
    text = "Test Licence text"
    digest = hashlib.sha256(text.encode()).hexdigest()
    (root / "lic@2026-07-29.txt").write_text(text)
    (root / "lic@2026-07-29.json").write_text(json.dumps(
        {"source_url": "https://x", "retrieved_on": "2026-07-29",
         "sha256": digest}))
    return LicenceStore(root)


def _cover(crop_id, transition=True):
    props = ({"cropland": 0.5, "tree_cover": 0.5} if transition
             else {"cropland": 1.0})
    return CoverLabel(crop_id=crop_id, proportions=tuple(sorted(props.items())),
                      entropy_bits=1.0 if transition else 0.0,
                      is_transition=transition, covered_fraction=1.0,
                      worldcover_version="v200-2021", worldcover_keys=("k",),
                      usable=True)


def _scene(crop_id):
    return SceneLabel(crop_id=crop_id, primary_family="agriculture",
                      disputed=False, dispute_reason=None,
                      top1_family="agriculture", top1_posterior=0.8,
                      posterior=(("agriculture", 0.8), ("forest", 0.1)),
                      secondary_families=("forest",), model_id=MODEL_ID,
                      table_version=TABLE.version)


@pytest.fixture()
def corpus(tmp_path):
    """A 24-crop synthetic corpus, fully labelled, split and packaged-ready."""
    cands = make_pool(24, block="naip", step=25_000.0, per_row=6,
                      licence_ref="lic@2026-07-29", source_id="us_naip",
                      product_id="naip_60cm", route_id="pc_blob",
                      acquired_start=date(2022, 7, 14),
                      acquired_end=date(2022, 7, 14), acquired_precision="day")
    crops_root = tmp_path / "crops"
    (crops_root / "crops").mkdir(parents=True)
    for c in cands:
        Image.new("RGB", (4, 4), (10, 20, 30)).save(crops_root / c.png_path)
    cover = {c.crop_id: _cover(c.crop_id, transition=(i % 2 == 0))
             for i, c in enumerate(cands)}
    scene = {c.crop_id: _scene(c.crop_id) for c in cands}
    seasons = season_table(cands)
    quotas = tuple(q for q in quota_table(24, TABLE.shares) if q.block == "naip")
    alloc = allocate(cands, cover=cover, scene=scene, quotas=quotas,
                     family_shares=TABLE.shares)
    selected = [c for c in cands if c.crop_id in set(alloc.selected)]
    families = {c.crop_id: scene[c.crop_id].primary_family for c in selected}
    split_result = make_splits(selected, families=families,
                               seasons={c.crop_id: seasons[c.crop_id]
                                        for c in selected}, cap=2)
    shipped = [c for c in selected if c.crop_id in split_result.assignment]
    ccr = {c.crop_id: build_ccr(c, cover[c.crop_id], scene[c.crop_id],
                                seasons[c.crop_id]) for c in shipped}
    return {"candidates": cands, "shipped": shipped, "cover": cover,
            "scene": scene, "seasons": seasons, "alloc": alloc,
            "split_result": split_result, "ccr": ccr, "crops_root": crops_root,
            "season_shortfalls": season_shortfalls(cands, seasons)}


def _rows(corpus):
    return build_rows(corpus["shipped"], cover=corpus["cover"],
                      scene=corpus["scene"], seasons=corpus["seasons"],
                      splits=corpus["split_result"].assignment,
                      ccr=corpus["ccr"])


# --- re-fetch record ---------------------------------------------------
def test_a_crop_without_a_refetch_record_is_refused(corpus):
    """Design §5 invariant 4."""
    from dataclasses import replace
    bad = replace(corpus["shipped"][0], provenance=None)
    with pytest.raises(PackagingRefused, match="no re-fetch record"):
        refetch_record(bad)


def test_the_refetch_record_carries_every_field_v2_needs(corpus):
    rec = refetch_record(corpus["shipped"][0])
    assert set(rec) >= {"source_id", "product_id", "route_id", "tile_id",
                        "native_window", "level", "transform", "crs",
                        "source_file_sha256"}


# --- the second gate call ----------------------------------------------
def test_packaging_calls_the_gate_again(corpus, probe_store):
    gate = verify_release_ready(_registry(), probe_store, _rows(corpus))
    assert gate["products"][0]["ok"] is True


def test_a_licence_that_flipped_since_pool_construction_refuses_packaging(
        corpus, probe_store):
    """Design §5 invariant 1: the second call is not redundant."""
    registry = _registry(rights=_rights(
        redistribute_pixels_crops={"decision": "deny"}))
    with pytest.raises(PackagingRefused, match="deny"):
        verify_release_ready(registry, probe_store, _rows(corpus))


def test_an_unprobed_route_refuses_packaging(corpus, tmp_path):
    empty = ProbeStore(tmp_path / "empty")
    with pytest.raises(PackagingRefused, match="no probe record"):
        verify_release_ready(_registry(), empty, _rows(corpus))


# --- shards ------------------------------------------------------------
def test_shards_hold_a_png_and_a_json_per_crop(corpus, tmp_path):
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    assert len(shards) == -(-len(rows) // 4)
    with tarfile.open(tmp_path / "s" / shards[0].name) as tar:
        names = tar.getnames()
    assert names == sorted(names)
    assert len(names) == 2 * len(shards[0].crop_ids)
    assert any(n.endswith(".png") for n in names)
    assert any(n.endswith(".json") for n in names)


def test_shards_are_byte_reproducible(corpus, tmp_path):
    rows = _rows(corpus)
    a = write_shards(rows, tmp_path / "a", crops_root=corpus["crops_root"],
                     shard_size=4)
    b = write_shards(rows, tmp_path / "b", crops_root=corpus["crops_root"],
                     shard_size=4)
    assert [s.sha256 for s in a] == [s.sha256 for s in b]


def test_shard_digests_match_the_files_on_disk(corpus, tmp_path):
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    for s in shards:
        blob = (tmp_path / "s" / s.name).read_bytes()
        assert hashlib.sha256(blob).hexdigest() == s.sha256


# --- parquet -----------------------------------------------------------
def test_the_metadata_table_carries_every_parent_section_6_field(corpus, tmp_path):
    rows = _rows(corpus)
    path = write_metadata_table(rows, tmp_path / "metadata.parquet")
    table = pq.read_table(path)
    for column in ("crop_id", "source_id", "product_id", "route_id",
                   "block", "acquired_start", "acquired_precision", "season",
                   "native_gsd_m", "delivered_gsd_m", "effective_gsd_m",
                   "licence_ref", "route_rendered", "refetch_record",
                   "ccr_v1", "split", "family", "qc_status", "qc_reasons",
                   "dedup_group", "geo_identity", "canonical_crop_hash"):
        assert column in table.column_names
    assert table.num_rows == len(rows)


def test_the_metadata_table_round_trips_the_ccr_record(corpus, tmp_path):
    rows = _rows(corpus)
    path = write_metadata_table(rows, tmp_path / "metadata.parquet")
    first = pq.read_table(path).to_pylist()[0]
    assert json.loads(first["ccr_v1"])["version"] == "ccr_v1"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_package.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.corpus.package'`.

- [ ] **Step 3: Implement**

Create `data/aerial/corpus/package.py`:

```python
"""Packaging: shards, one Parquet table, every manifest, and the dataset card
(design D7, §7.5).

Two rules from design §5 are enforced here and nowhere else:

  * invariant 1 - `gate.release_ready` is called AGAIN at packaging. It is not
    redundant: a licence snapshot can change between pool construction and
    packaging, and the corpus is only releasable under the licences that hold
    when it is written.
  * invariant 4 - a crop with no re-fetch record is a bug, not a degraded
    crop. Packaging refuses it.

Design §7.5: a statistic the pilot cannot produce is a shortfall and is
reported as one. Every report here therefore has a shortfall channel, and the
QC report accounts for EVERY candidate exactly once - a report that counts
only survivors cannot be audited.
"""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from data.aerial.corpus.allocate import CAP_NAMES
from data.aerial.corpus.ccr import CANONICAL_GSD_M, ccr_gaps, ccr_to_json
from data.aerial.corpus.label_cover import (
    MIN_COVERED_FRACTION, TRANSITION_ENTROPY_BITS,
)
from data.aerial.corpus.splits import BUFFER_M, MAX_BALANCE_TV
from data.aerial.gate import DEFAULT_USES, release_ready

SHARD_SIZE = 2_000
SHARD_NAME = "crops-{index:05d}.tar"
# Fixed tar member metadata: shards must be byte-reproducible, and mtime, uid
# and umask are exactly the things that would otherwise vary between runs.
_TAR_MODE = 0o644


class PackagingRefused(RuntimeError):
    """Packaging found a reason the corpus may not be written as a release."""


@dataclass(frozen=True)
class ShardRecord:
    name: str
    crop_ids: tuple[str, ...]
    sha256: str
    bytes: int


def refetch_record(candidate) -> dict:
    p = candidate.provenance
    if p is None:
        raise PackagingRefused(
            f"{candidate.crop_id}: no re-fetch record. Design §5 invariant 4: a "
            f"crop with no re-fetch record is a bug, not a degraded crop.")
    return {"source_id": p.source_id, "product_id": p.product_id,
            "route_id": p.route_id, "tile_id": p.tile_id,
            "native_window": list(p.native_window), "level": p.level,
            "transform": list(p.transform), "crs": p.crs,
            "source_file_sha256": p.source_file_sha256,
            "licence_ref": p.licence_ref, "route_rendered": p.route_rendered,
            "delivered_gsd_m": p.delivered_gsd_m}


def build_rows(candidates: Sequence, *, cover: Mapping, scene: Mapping,
               seasons: Mapping, splits: Mapping, ccr: Mapping) -> list[dict]:
    by_id = {c.crop_id: c for c in candidates}
    rows = []
    for crop_id in sorted(splits):
        c = by_id[crop_id]
        cv, sc = cover[crop_id], scene[crop_id]
        lon, lat = c.centroid_lonlat
        rows.append({
            "crop_id": crop_id, "source_id": c.source_id,
            "product_id": c.product_id, "route_id": c.route_id,
            "tile_id": c.tile_id, "block": c.block, "provider": c.provider,
            "survey_id": c.survey_id, "admin_region": c.admin_region,
            "crs": c.crs, "bbox_west": c.bbox[0], "bbox_south": c.bbox[1],
            "bbox_east": c.bbox[2], "bbox_north": c.bbox[3],
            "lon": lon, "lat": lat, "spatial_cell_id": c.spatial_cell_id,
            "split_block_id": c.split_block_id, "geo_identity": c.geo_identity,
            "canonical_crop_hash": c.canonical_crop_hash,
            "native_gsd_m": c.native_gsd_m, "delivered_gsd_m": c.delivered_gsd_m,
            "effective_gsd_m": CANONICAL_GSD_M,
            "acquired_start": c.acquired_start.isoformat() if c.acquired_start else None,
            "acquired_end": c.acquired_end.isoformat() if c.acquired_end else None,
            "acquired_precision": c.acquired_precision,
            "valid_fraction": c.valid_fraction, "quality_score": c.quality_score,
            # parent §6 requires QC status and the dedup hashes per crop, so
            # the shipped table carries them even though every shipped crop
            # passed QC and survived dedup by construction.
            "qc_status": c.qc_status, "qc_reasons": json.dumps(list(c.qc_reasons)),
            "dedup_group": c.dedup_group, "dedup_survivor": c.dedup_survivor,
            "licence_ref": c.licence_ref, "route_rendered": c.route_rendered,
            "family": sc.primary_family, "family_disputed": sc.disputed,
            "secondary_families": json.dumps(list(sc.secondary_families)),
            "scene_model_id": sc.model_id,
            "cover_proportions": json.dumps({k: v for k, v in cv.proportions}),
            "entropy_bits": cv.entropy_bits, "is_transition": cv.is_transition,
            "worldcover_version": cv.worldcover_version,
            "season": seasons[crop_id], "split": splits[crop_id],
            "ccr_v1": ccr_to_json(ccr[crop_id]),
            "refetch_record": json.dumps(refetch_record(c), sort_keys=True),
            "png_path": c.png_path,
        })
    return rows


def verify_release_ready(registry, probe_store, rows: Sequence[Mapping], *,
                         uses: Sequence[str] = DEFAULT_USES) -> dict:
    """Design §5 invariant 1's SECOND gate call. A licence snapshot can change
    between pool construction and packaging, so this is not redundant."""
    products = sorted({(r["source_id"], r["product_id"]) for r in rows})
    index = {(s.id, p.id): (s, p) for s in registry.sources for p in s.products}
    checked, reasons = [], []
    for key in products:
        if key not in index:
            reasons.append(f"{key[0]}/{key[1]}: not in the registry")
            continue
        src, prod = index[key]
        result = release_ready(registry, src, prod, probe_store, uses)
        checked.append({"source_id": key[0], "product_id": key[1],
                        "ok": result.ok, "reasons": list(result.reasons)})
        if not result.ok:
            reasons.extend(f"{key[0]}/{key[1]}: {r}" for r in result.reasons)
    if reasons:
        raise PackagingRefused(
            "release gate refused at packaging time: " + "; ".join(reasons))
    return {"uses": list(uses), "products": checked}


def _tar_add(tar: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(payload)
    info.mtime = 0
    info.mode = _TAR_MODE
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.type = tarfile.REGTYPE
    tar.addfile(info, io.BytesIO(payload))


def write_shards(rows: Sequence[Mapping], out_dir: Path, *, crops_root: Path,
                 shard_size: int = SHARD_SIZE) -> tuple[ShardRecord, ...]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["crop_id"])
    shards = []
    for index in range(0, len(ordered), shard_size):
        chunk = ordered[index:index + shard_size]
        name = SHARD_NAME.format(index=index // shard_size)
        path = out_dir / name
        with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tar:
            for row in chunk:
                # `.json` before `.png` so the whole member list is sorted:
                # WebDataset groups by basename and does not care, but a
                # sorted listing is one less thing that can differ per run.
                sidecar = json.dumps(dict(row), sort_keys=True).encode()
                _tar_add(tar, f"{row['crop_id']}.json", sidecar)
                png = (Path(crops_root) / row["png_path"]).read_bytes()
                _tar_add(tar, f"{row['crop_id']}.png", png)
        blob = path.read_bytes()
        shards.append(ShardRecord(name=name,
                                  crop_ids=tuple(r["crop_id"] for r in chunk),
                                  sha256=hashlib.sha256(blob).hexdigest(),
                                  bytes=len(blob)))
    return tuple(shards)


def write_metadata_table(rows: Sequence[Mapping], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["crop_id"])
    columns = list(ordered[0]) if ordered else []
    table = pa.table({c: [r[c] for r in ordered] for c in columns})
    pq.write_table(table, path)
    return path
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_package.py -v`
Expected: PASS, 10 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `565 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/package.py data/aerial/tests/test_corpus_package.py
git commit -m "corpus: second release-gate call, reproducible shards, Parquet table

Design §5 invariant 1 - the gate runs again at packaging, and a test proves
a licence right that flipped to deny since pool construction stops the
release. Invariant 4 - a crop with no re-fetch record is refused. Tar
members carry fixed mtime, mode and ownership in USTAR format, so two runs
of the same corpus produce byte-identical shards."
```

---

## Task 14: `package.py` part 2 — manifests, shortfall report, dataset card

**Files:**
- Modify: `data/aerial/corpus/package.py` (append)
- Test: `data/aerial/tests/test_corpus_package.py` (append)

**Interfaces:**
- Consumes: everything from Tasks 3–13.
- Produces: `licence_manifest(registry, licence_store, refs, *, uses, scene_model_id) -> dict`, `source_route_manifest(registry, rows) -> dict`, `qc_report(all_candidates, alloc, split_result, rows) -> dict`, `distribution_stats(rows) -> dict`, `split_manifest(split_result) -> dict`, `shortfall_report(alloc, season_shortfalls, split_result, gaps, *, min_transition_fraction) -> dict`, `CARD_TEMPLATE`, `dataset_card(...) -> str`, `class PackageResult`, `package(...) -> PackageResult`.

Design §7.5's shipping list, in full: per-crop provenance and re-fetch records, the licence manifest with archived instruments and their sha256, source and route manifests, the QC report with every rejection reason and count, distribution statistics over block × family × season × provider × region, the split manifest with buffer accounting, the shortfall report naming every quota cell and every cap that bound, and the dataset card.

The QC report **accounts for every candidate exactly once** — a report that counts only survivors cannot be audited (design §5 invariant 5) — and a test asserts the buckets sum to the pool size.

The dataset card must state, in words, what is otherwise implicit: that the provider cap does not apply to `naip` or `southern`, that `si_neighbours` allows 30 crops per 10 km cell, that RemoteCLIP is not ground truth, that the pilot does not claim winter coverage, and how the 600-crop eval cap was derived. Tests assert those sentences are present.

- [ ] **Step 1: Write the failing test (append)**

Append to `data/aerial/tests/test_corpus_package.py`:

```python
# --- manifests ---------------------------------------------------------
from data.aerial.corpus.ccr import ccr_gaps
from data.aerial.corpus.package import (
    dataset_card, distribution_stats, licence_manifest, package, qc_report,
    shortfall_report, source_route_manifest, split_manifest,
)


def test_the_licence_manifest_archives_the_instrument_and_its_digest(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"])
    entry = man["corpus_licences"][0]
    assert entry["instrument"] == "Test Licence"
    assert len(entry["sha256"]) == 64
    assert entry["attribution_string"] == "© Test Provider"
    assert entry["rights"]["train_research"] == "allow"


def test_the_licence_manifest_lists_the_worldcover_stratification_source(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"])
    assert man["stratification_sources"][0]["id"] == "esa_worldcover"
    assert "no pixels redistributed" in man["stratification_sources"][0]["role"]


def test_the_licence_manifest_records_the_labelling_model_as_unverified(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"],
                           scene_model_id=MODEL_ID)
    assert man["labelling_models"][0]["model_id"] == MODEL_ID
    assert man["labelling_models"][0]["licence_status"] == "unverified"


def test_a_stale_licence_snapshot_refuses_packaging(corpus, licence_store):
    with pytest.raises(PackagingRefused, match="current snapshot"):
        licence_manifest(_registry(), licence_store, ["lic@2020-01-01"])


def test_the_source_manifest_counts_crops_per_route(corpus):
    man = source_route_manifest(_registry(), _rows(corpus))
    entry = man["sources"][0]
    assert entry["route_id"] == "pc_blob"
    assert entry["crops"] == len(_rows(corpus))
    assert entry["route_rendered"] is False
    assert entry["verification"] == "verified_2026-07-29"


def test_the_qc_report_accounts_for_every_candidate_exactly_once(corpus):
    rows = _rows(corpus)
    report = qc_report(corpus["candidates"], corpus["alloc"],
                       corpus["split_result"], rows)
    assert report["candidates"] == len(corpus["candidates"])
    assert sum(report["buckets"].values()) == len(corpus["candidates"])
    assert report["buckets"]["shipped"] == len(rows)


def test_the_qc_report_names_every_cap_even_when_it_never_bound(corpus):
    report = qc_report(corpus["candidates"], corpus["alloc"],
                       corpus["split_result"], _rows(corpus))
    assert set(report["cap_rejections"]) == {
        "provider", "survey", "admin_region", "source_tile", "spatial_cell",
        "min_separation"}


def test_distribution_statistics_cover_block_family_season_provider_region(corpus):
    stats = distribution_stats(_rows(corpus))
    assert set(stats) >= {"block", "family", "season", "provider",
                          "admin_region", "block_family_season",
                          "transition_fraction"}
    assert sum(stats["block"].values()) == len(_rows(corpus))


def test_the_split_manifest_accounts_for_the_buffer(corpus):
    man = split_manifest(corpus["split_result"])
    assert man["buffer_m"] == 10_000.0
    assert "discarded" in man
    d = man["measured_min_inter_split_distance_m"]
    assert d is None or d >= 10_000.0


def test_the_shortfall_report_names_the_winter_gap_and_the_unmeasurable_slots(
        corpus):
    report = shortfall_report(corpus["alloc"], corpus["season_shortfalls"],
                              corpus["split_result"],
                              ccr_gaps(list(corpus["ccr"].values())))
    ids = {item["id"] for item in report["items"]}
    assert any(i.startswith("season:winter_not_claimed") for i in ids)
    assert "ccr:material_adjectives" in ids
    assert "ccr:snow" in ids
    assert report["count"] == len(report["items"])


# --- end to end --------------------------------------------------------
def test_package_writes_every_required_artefact(corpus, tmp_path, probe_store,
                                                licence_store):
    result = package(
        corpus["shipped"], cover=corpus["cover"], scene=corpus["scene"],
        seasons=corpus["seasons"], splits=corpus["split_result"].assignment,
        ccr=corpus["ccr"], alloc=corpus["alloc"],
        split_result=corpus["split_result"],
        season_shortfalls=corpus["season_shortfalls"], registry=_registry(),
        probe_store=probe_store, licence_store=licence_store,
        out_dir=tmp_path / "release", crops_root=corpus["crops_root"],
        scene_model_id=MODEL_ID, shard_size=4)
    for name in ("metadata.parquet", "DATASET_CARD.md", "licences.json",
                 "sources.json", "qc_report.json", "distribution.json",
                 "splits.json", "shortfalls.json", "shards.json", "gate.json"):
        assert (tmp_path / "release" / name).exists(), name
    assert result.rows == len(corpus["shipped"])
    assert result.shards


def test_the_dataset_card_states_what_the_pilot_does_not_claim(
        corpus, licence_store):
    rows = _rows(corpus)
    licences = licence_manifest(_registry(), licence_store,
                                [r["licence_ref"] for r in rows],
                                scene_model_id=MODEL_ID)
    shortfalls = shortfall_report(corpus["alloc"], corpus["season_shortfalls"],
                                  corpus["split_result"],
                                  ccr_gaps(list(corpus["ccr"].values())))
    card = dataset_card(rows=rows, alloc=corpus["alloc"],
                        split_result=corpus["split_result"],
                        shortfalls=shortfalls, licences=licences,
                        shards=(), scene_model_id=MODEL_ID)
    assert "The pilot does not claim winter coverage" in card
    assert "provider cap is not applied to the `naip` or `southern` blocks" in card
    assert "RemoteCLIP is not ground truth" in card
    assert "<= 30 crops per 10 km cell, not 12" in card
    assert "© Test Provider" in card
    assert "© ESA WorldCover project 2021" in card
    assert "1.2%" in card
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python -m pytest data/aerial/tests/test_corpus_package.py -v`
Expected: FAIL — `ImportError: cannot import name 'licence_manifest' from 'data.aerial.corpus.package'`.

- [ ] **Step 3: Implement (append)**

Append to `data/aerial/corpus/package.py`:

```python
def licence_manifest(registry, licence_store, refs: Sequence[str], *,
                     uses: Sequence[str] = DEFAULT_USES,
                     scene_model_id: str | None = None) -> dict:
    entries = []
    for ref in sorted(set(refs)):
        licence_id = ref.split("@", 1)[0]
        lic = registry.licences.get(licence_id)
        if lic is None:
            raise PackagingRefused(f"licence {ref} does not resolve in the registry")
        if ref != lic.snapshot_id:
            raise PackagingRefused(
                f"crop licence ref {ref} is not licence {licence_id}'s current "
                f"snapshot {lic.snapshot_id}")
        snapshot = licence_store.load(lic.snapshot_id)
        licence_store.verify(lic.snapshot_id)
        entries.append({
            "licence_ref": ref, "instrument": lic.instrument, "spdx": lic.spdx,
            "snapshot_id": lic.snapshot_id, "source_url": snapshot.source_url,
            "retrieved_on": snapshot.retrieved_on, "sha256": snapshot.sha256,
            "attribution_required": lic.attribution.required,
            "attribution_string": lic.attribution.string,
            "rights": {use: (lic.rights[use].decision if use in lic.rights
                             else "unknown") for use in uses},
        })
    strat = []
    for s in registry.stratification_sources:
        lic = registry.licences.get(s.licence.split("@", 1)[0])
        strat.append({"id": s.id, "name": s.name, "licence_ref": s.licence,
                      "instrument": lic.instrument if lic else None,
                      "attribution_string": s.attribution_string,
                      "role": "label source, no pixels redistributed"})
    return {
        "uses": list(uses), "corpus_licences": entries,
        "stratification_sources": strat,
        "labelling_models": [{
            "model_id": scene_model_id,
            "licence_status": "unverified",
            "note": ("The RemoteCLIP checkpoint's licence is not established by "
                     "an archived instrument. Scene-family labels derived from "
                     "it ship with the corpus; this is recorded as a shortfall, "
                     "not as a licence claim."),
        }] if scene_model_id else [],
    }


def source_route_manifest(registry, rows: Sequence[Mapping]) -> dict:
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for r in rows:
        counts[(r["source_id"], r["product_id"], r["route_id"])] += 1
    index = {(s.id, p.id): (s, p) for s in registry.sources for p in s.products}
    out = []
    for (source_id, product_id, route_id), n in sorted(counts.items()):
        src, prod = index.get((source_id, product_id), (None, None))
        route = None
        if prod is not None:
            route = next((r for r in prod.access_routes if r.id == route_id), None)
        out.append({
            "source_id": source_id, "product_id": product_id,
            "route_id": route_id, "crops": n,
            "block": src.block if src else None,
            "countries": list(src.countries) if src else [],
            "native_gsd_m_min": prod.native_gsd_m.min if prod else None,
            "native_gsd_m_max": prod.native_gsd_m.max if prod else None,
            "delivered_gsd_m": route.delivered_gsd_m if route else None,
            "route_rendered": route.rendered if route else None,
            "verification": route.verification if route else None,
        })
    return {"sources": out}


def qc_report(all_candidates: Sequence, alloc, split_result,
              rows: Sequence[Mapping]) -> dict:
    """Every candidate lands in exactly one bucket. A report that counts only
    survivors cannot be audited (design §5 invariant 5)."""
    shipped = {r["crop_id"] for r in rows}
    discarded = dict(split_result.discarded)
    buckets: dict[str, int] = defaultdict(int)
    accounted = 0
    for c in all_candidates:
        accounted += 1
        if c.crop_id in shipped:
            buckets["shipped"] += 1
        elif c.crop_id in discarded:
            buckets["split_" + discarded[c.crop_id].split(":", 1)[0]] += 1
        elif c.crop_id in alloc.excluded:
            buckets["excluded_" + alloc.excluded[c.crop_id].split(":", 1)[0]] += 1
        elif c.crop_id in alloc.selected:
            buckets["selected_then_dropped"] += 1
        else:
            buckets["not_selected"] += 1
    reasons: dict[str, int] = defaultdict(int)
    for c in all_candidates:
        for reason in c.qc_reasons:
            reasons[reason] += 1
    if sum(buckets.values()) != accounted:  # pragma: no cover - guard
        raise PackagingRefused("QC accounting does not balance")
    return {"candidates": accounted, "buckets": dict(sorted(buckets.items())),
            "qc_rejection_reasons": dict(sorted(reasons.items())),
            "cap_rejections": {
                name: sum(dict(cell.rejections).get(name, 0) for cell in alloc.cells)
                for name in CAP_NAMES},
            "thresholds": {"min_cover_fraction": MIN_COVERED_FRACTION,
                           "transition_entropy_bits": TRANSITION_ENTROPY_BITS}}


def distribution_stats(rows: Sequence[Mapping]) -> dict:
    dims = ("block", "family", "season", "provider", "admin_region")
    out: dict[str, dict] = {}
    for dim in dims:
        counts: dict[str, int] = defaultdict(int)
        for r in rows:
            counts[str(r[dim])] += 1
        out[dim] = dict(sorted(counts.items()))
    cross: dict[str, int] = defaultdict(int)
    for r in rows:
        cross[f"{r['block']}|{r['family']}|{r['season']}"] += 1
    out["block_family_season"] = dict(sorted(cross.items()))
    out["transition_fraction"] = (
        sum(1 for r in rows if r["is_transition"]) / len(rows)) if rows else 0.0
    return out


def split_manifest(split_result) -> dict:
    return {
        "counts": dict(split_result.counts),
        "eval_cap": split_result.eval_cap,
        "seed": split_result.seed,
        "buffer_m": BUFFER_M,
        "measured_min_inter_split_distance_m": split_result.min_inter_split_distance_m,
        "blocks_demoted_to_train": dict(sorted(split_result.demoted_blocks.items())),
        "discarded": {"total": len(split_result.discarded),
                      "by_reason": _count_reasons(split_result.discarded)},
        "balance_total_variation": {k: dict(v) for k, v in split_result.balance.items()},
        "max_balance_total_variation": MAX_BALANCE_TV,
    }


def _count_reasons(pairs) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for _crop_id, reason in pairs:
        counts[reason.split(":", 1)[0]] += 1
    return dict(sorted(counts.items()))


def shortfall_report(alloc, season_shortfalls, split_result, gaps,
                     *, min_transition_fraction: float = 0.30) -> dict:
    items = []
    for cell in alloc.shortfall_cells:
        items.append({
            "id": f"quota:{cell.block}:{cell.family}", "kind": "quota_cell",
            "target": cell.target, "actual": cell.filled, "deficit": cell.deficit,
            "binding": list(cell.binding_caps) or (
                ["eligible_pool_exhausted"] if cell.eligible_exhausted else []),
            "cap_rejections": {k: v for k, v in cell.rejections},
            "description": (f"block {cell.block} x family {cell.family} filled "
                            f"{cell.filled} of {cell.target}"),
        })
    for block in alloc.blocks:
        if block.deficit:
            items.append({
                "id": f"block:{block.block}", "kind": "block_total",
                "target": block.target, "actual": block.filled,
                "deficit": block.deficit, "binding": [],
                "description": (f"block {block.block} filled {block.filled} of "
                                f"{block.target}; parent §3's block share is "
                                f"UNMET for this block")})
    if alloc.transition_fraction < min_transition_fraction:
        items.append({
            "id": "transition_entropy", "kind": "transition_quota",
            "target": min_transition_fraction,
            "actual": alloc.transition_fraction,
            "deficit": min_transition_fraction - alloc.transition_fraction,
            "binding": ["no_high_entropy_alternates_in_cell"],
            "description": (f"parent §7 asks for >={min_transition_fraction:.0%} of "
                            f"crops above {TRANSITION_ENTROPY_BITS} bits of "
                            f"land-cover entropy; the corpus reaches "
                            f"{alloc.transition_fraction:.1%}")})
    for s in season_shortfalls:
        items.append({"id": f"season:{s.kind}:{s.block or 'all'}:{s.season}",
                      "kind": s.kind, "target": None, "actual": s.count,
                      "deficit": None, "binding": [],
                      "description": s.description})
    for s in split_result.shortfalls:
        items.append({"id": f"split:{s.kind}:{s.split}:{s.dimension or '-'}",
                      "kind": s.kind, "target": s.target, "actual": s.actual,
                      "deficit": None, "binding": [],
                      "description": s.description})
    for g in gaps:
        items.append({"id": f"ccr:{g.field}", "kind": "unmeasurable_field",
                      "target": None, "actual": 0, "deficit": g.count,
                      "binding": [g.reason], "description": g.description})
    return {"count": len(items), "items": items}


CARD_TEMPLATE = """# SD3.5L aerial adaptation corpus - {pilot_name}

Generated by `data/aerial/corpus/package.py`. Every number below is measured
from the shipped corpus, not asserted.

## What this is

{total} crops of {crop_px} px at {gsd} m, lossless PNG, packaged as
{shards} WebDataset shards of up to {shard_size} crops with one Parquet
metadata table. Authority: `Sd35l_aerial_dataset_v1.3.md` (parent) and
`docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md` §7 (the pilot).

## Composition

Block totals: {block_counts}

Scene families: {family_counts}

Seasons: {season_counts}

## Anti-dominance caps, and where they do not apply

Caps are hard upper bounds evaluated during allocation. Two calibrations are
deliberate and are stated here rather than left implicit:

* **The provider cap is not applied to the `naip` or `southern` blocks.**
  Parent §3 defines those blocks as single programmes (USDA NAIP; NZ LINZ and
  other verified-open southern sources), so a provider cap would make them
  infeasible by construction. Anti-dominance there is carried entirely by the
  survey, administrative-region, source-tile, spatial-cell and 2 km separation
  caps.
* **`si_neighbours` allows <= 30 crops per 10 km cell, not 12.** Parent §3
  draws that block at "~30% sampling density"; a 12-crop cap would contradict
  the parent spec rather than tighten it.

Cap rejections during allocation: {cap_rejections}

## Seasons: what this corpus does not claim

**The pilot does not claim winter coverage.** Season is derived only from
dates good enough to support it; year-precision dates, missing dates and
ranges crossing a season boundary all yield `unknown`, which is a first-class
label reported as its own category. Measured: swisstopo publishes a
`YYYY-01-01` sentinel (600 of 600 items sampled), so every swisstopo crop is
`unknown`; NZ LINZ carries season-crossing collection ranges; NAIP is 64%
June-August with near-zero winter. Parent §8's "all seasons represented" is
UNMET and is recorded in `shortfalls.json` as a quantified shortfall. It is
never satisfied by relabelling.

## Labels

Land cover is measured from ESA WorldCover ({worldcover_version}, CC-BY-4.0)
by area. The transition quota uses Shannon entropy over those proportions with
a threshold of {entropy_bits} bits; the corpus reaches
{transition_fraction:.1%} against parent §7's 30%.

Scene family comes from two independent sources that must agree.
**RemoteCLIP is not ground truth** (parent §7): its argmax becomes the primary
family only where WorldCover's measured proportions do not contradict it, and
a crop whose sources disagree is `family_disputed` and is excluded from the
quota units. The predicates live in `scene_families.yaml` so they can be
audited without reading code. Labelling model: {scene_model_id} (licence
status: unverified - see `licences.json`).

## Splits

90/5/5 by 20 km geographic blocks, hashed deterministically. Validation and
test are capped at {eval_cap} crops each: parent §2 caps them at 3,000 for a
250,000-crop corpus (1.2%), and 1.2% of {total} is {eval_cap}. At this scale a
3,000 cap could never bind, since 5% of {total} is {five_percent}, so the
parent's "surplus goes to train" rule would stop meaning anything. Surplus is
returned to train at whole-block granularity, never per crop, so no training
crop is left inside an evaluation block.

Measured minimum distance between crops in different splits:
{min_distance} (buffer requirement: {buffer_m} m).

Accepted cost: distributional metrics needing >= 2,000 samples (FID and
relatives) are not reliably estimable on {eval_cap} crops. Any such number
reported on this pilot must carry its sample size.

## Known shortfalls

{shortfall_summary}

The full machine-readable list is `shortfalls.json`.

## Attribution

{attributions}
"""


def dataset_card(*, rows, alloc, split_result, shortfalls, licences,
                 shards, scene_model_id, pilot_name="pilot-50k") -> str:
    stats = distribution_stats(rows)
    attributions = []
    for entry in licences["corpus_licences"]:
        if entry["attribution_required"] and entry["attribution_string"]:
            attributions.append(f"* {entry['attribution_string']}")
    for entry in licences["stratification_sources"]:
        attributions.append(f"* {entry['attribution_string']}")
    summary = "\n".join(
        f"* `{item['id']}` - {item['description']}"
        for item in shortfalls["items"]) or "* none"
    worldcover_versions = sorted({r["worldcover_version"] for r in rows})
    min_distance = split_result.min_inter_split_distance_m
    return CARD_TEMPLATE.format(
        pilot_name=pilot_name, total=len(rows), crop_px="1024x1024",
        gsd=CANONICAL_GSD_M, shards=len(shards), shard_size=SHARD_SIZE,
        block_counts=json.dumps(stats["block"], sort_keys=True),
        family_counts=json.dumps(stats["family"], sort_keys=True),
        season_counts=json.dumps(stats["season"], sort_keys=True),
        cap_rejections=json.dumps(
            {name: sum(dict(c.rejections).get(name, 0) for c in alloc.cells)
             for name in CAP_NAMES}, sort_keys=True),
        worldcover_version=", ".join(worldcover_versions),
        entropy_bits=TRANSITION_ENTROPY_BITS,
        transition_fraction=stats["transition_fraction"],
        scene_model_id=scene_model_id,
        eval_cap=split_result.eval_cap,
        five_percent=int(len(rows) * 0.05),
        min_distance=("no cross-split pair within the search radius"
                      if min_distance is None else f"{min_distance:.0f} m"),
        buffer_m=int(BUFFER_M),
        shortfall_summary=summary,
        attributions="\n".join(sorted(set(attributions))) or "* none recorded",
    )


@dataclass(frozen=True)
class PackageResult:
    out_dir: Path
    rows: int
    shards: tuple[ShardRecord, ...]
    files: tuple[str, ...]


def package(candidates: Sequence, *, cover, scene, seasons, splits, ccr,
            alloc, split_result, season_shortfalls, registry, probe_store,
            licence_store, out_dir: Path, crops_root: Path,
            scene_model_id: str, uses: Sequence[str] = DEFAULT_USES,
            shard_size: int = SHARD_SIZE) -> PackageResult:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = build_rows(candidates, cover=cover, scene=scene, seasons=seasons,
                      splits=splits, ccr=ccr)
    gate = verify_release_ready(registry, probe_store, rows, uses=uses)

    shards = write_shards(rows, out_dir / "shards", crops_root=crops_root,
                          shard_size=shard_size)
    write_metadata_table(rows, out_dir / "metadata.parquet")

    licences = licence_manifest(registry, licence_store,
                                [r["licence_ref"] for r in rows], uses=uses,
                                scene_model_id=scene_model_id)
    gaps = ccr_gaps([ccr[r["crop_id"]] for r in rows])
    shortfalls = shortfall_report(alloc, season_shortfalls, split_result, gaps)

    documents = {
        "gate.json": gate,
        "licences.json": licences,
        "sources.json": source_route_manifest(registry, rows),
        "qc_report.json": qc_report(candidates, alloc, split_result, rows),
        "distribution.json": distribution_stats(rows),
        "splits.json": split_manifest(split_result),
        "shortfalls.json": shortfalls,
        "shards.json": {"shard_size": shard_size,
                        "shards": [{"name": s.name, "sha256": s.sha256,
                                    "bytes": s.bytes, "crops": len(s.crop_ids)}
                                   for s in shards]},
    }
    for name, payload in documents.items():
        (out_dir / name).write_text(json.dumps(payload, indent=2, sort_keys=True,
                                               default=str) + "\n")
    (out_dir / "DATASET_CARD.md").write_text(dataset_card(
        rows=rows, alloc=alloc, split_result=split_result,
        shortfalls=shortfalls, licences=licences, shards=shards,
        scene_model_id=scene_model_id))

    files = tuple(sorted(list(documents) + ["metadata.parquet", "DATASET_CARD.md"]))
    return PackageResult(out_dir=out_dir, rows=len(rows), shards=shards,
                         files=files)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest data/aerial/tests/test_corpus_package.py -v`
Expected: PASS, 22 tests.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: `577 passed`.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/corpus/package.py data/aerial/tests/test_corpus_package.py
git commit -m "corpus: manifests, shortfall report and generated dataset card

Design §7.5's full shipping list. The QC report accounts for every
candidate exactly once, so it can be audited rather than merely believed.
The dataset card states what would otherwise be implicit: no provider cap
on naip or southern, 30 crops per 10 km cell in si_neighbours, RemoteCLIP
is not ground truth, no winter coverage is claimed, and where the 600-crop
eval cap came from. Every one of those sentences is asserted by a test."
```

---

## Risks and open concerns

These are recorded here because the plan cannot resolve them alone; each one
either belongs to the ingest half, to the source registry, or to a run of the
real allocator against the real pool.

**R1 — `eu_rest` and `si_neighbours` have far less slack than design D3
assumes.** D3 sizes the candidate pool at ~1.7× the shipped corpus because QC,
dedup and buffer discard all remove *labelled* candidates. Design §7.3's
capacity table gives `si_neighbours` 12,370 against a 10,000 target (+24%) and
`eu_rest` 18,192 against 15,000 (+21%). Those capacities are already
cap-limited ceilings, so QC and dedup attrition eats directly into them: at
D3's own implied attrition the two blocks under-fill. The allocator will name
the cells; the fix is more sources in those two blocks, not a looser cap.

**R2 — the 2 km separation cap makes the `si_neighbours` 30-per-cell cap
geometrically unreachable.** With centres ≥ 2 km apart, a 10 km × 10 km cell
holds at most `100 / (√3/2 × 2²) ≈ 28` crops under ideal hexagonal packing, and
fewer once neighbouring cells compete for the boundary. The effective cell cap
in `si_neighbours` is therefore ~25, not 30, and the shortfall report will name
`min_separation` rather than `spatial_cell` as the binding cap. Consequence for
design §7.3's capacity table: IT FVG's 79 cells × 30 = 2,370 becomes ~1,975, so
the `si_neighbours` capacity is nearer 11,975 than 12,370 — still above the
10,000 target, but the margin is ~20%, not 24%. This is a reporting-accuracy
concern, not a blocker. Nothing here should be "fixed" by relaxing the 2 km
rule: adjacency control is the point.

**R3 — `admin_region` must be sub-national, and that is the ingest half's
decision.** The region cap is 20% of the block target. For `si_neighbours` that
is 2,000 crops. If `admin_region` is recorded at country granularity, Slovenia
alone caps at 2,000 against a 5,000 provider allowance, and the block becomes
infeasible by construction — three countries could supply at most 6,000 of the
10,000 needed. The ingest half must record SI statistical regions, CH cantons,
IT provinces, DE Länder, US states and NZ regions. This is stated in the
Prerequisite table and is worth confirming before the first real run.

**R4 — a share cap floors to zero for tiny block targets.** `int(0.15 ×
target)` is 0 for any block target under 7, which blocks every candidate. At
pilot scale the limits are 1,500–7,500 and this never arises; it does arise in
unit tests, which is why the test module defines a `LOOSE` cap set instead. Do
not "fix" this by rounding the cap up: at real scale that would weaken a cap
the design fixed deliberately.

**R5 — the RemoteCLIP checkpoint's licence is not established.** The repository
is ungated and reachable, but no archived instrument backs it. Scene-family
labels derived from it ship with the corpus, so `licences.json` records the
model id with `licence_status: "unverified"` and the dataset card says so. An
`EvidenceStore` record and a registry entry are needed before any public
release. Refusing to package on this today would block the pilot for a
question the pilot does not answer; reporting it is the honest middle.

**R6 — WorldCover's epoch does not match every crop's acquisition year.**
v200 is a 2021 annual composite. A 2023 NAIP crop over a new housing estate is
scored against 2021 land cover, which will disagree most often exactly where
the `construction` family lives. The version is recorded per crop
(`worldcover_version`) so the disagreement is measurable after the fact, and
`family_disputed` absorbs the worst cases rather than mislabelling them.

**R7 — the transition quota and the family quotas pull against each other.**
`agriculture` and `forest` are 40% of the corpus and are single-class-dominant
by definition, so most of their crops sit below 1.0 bit. The remaining 60% must
therefore carry nearly all of the ≥ 30% transition requirement, which is
arithmetically fine (mixed-settlement families are naturally high-entropy) but
leaves little headroom. If the repair cannot reach 30%, the answer is a larger
pool in the mixed families, not a lower entropy threshold.

---

## Execution notes

- **Parallel-safe grouping** (repeated from the File Structure section): after
  Task 1, run Tasks 2, 3, 4 and 6 in parallel. Task 5 follows Task 4 (same
  file). Tasks 7 → 8 → 9 → 10 are strictly sequential (one file). Task 11 may
  run in parallel with 7–10 once Task 2 has landed. Task 12 may run in parallel
  with 7–11 once Tasks 3, 5 and 6 have landed. Tasks 13 and 14 are last and
  sequential.
- **Every task ends with `python -m pytest data/aerial -q` green** and one
  commit. The expected cumulative counts are stated per task; if a count is off,
  find out why before committing rather than adjusting the number.
- **Nothing in this plan fetches imagery.** The two network paths — the
  WorldCover window read and the RemoteCLIP checkpoint download — are reachable
  only through `python -m data.aerial.corpus.label_cover` and
  `python -m data.aerial.corpus.label_scene --download`, matching the existing
  `data/aerial/probe/measure_*.py` convention of live code in the module and
  fully stubbed tests.
