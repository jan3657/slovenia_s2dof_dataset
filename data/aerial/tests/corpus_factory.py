"""Deterministic `CropCandidate` and label factories shared by every corpus
test. No test may build a candidate by hand: the field set is a contract
(`test_corpus_contract.py`) and one construction site keeps it that way.

`CropCandidate.__post_init__` validates its own row: the crop id must be a
lattice id of the form `<product_id>__epsg<code>__<ix>_<iy>` and the bbox must
be exactly the 1024 m square that id encodes. Everything here is therefore
built ON the crop lattice rather than at arbitrary metre offsets - a factory
that produced rows the ingest half's validator rejects would be testing a
record the pipeline can never see.

Two consequences the selection tests rely on:

  * a requested `step` is realised as a WHOLE number of 1024 m crop cells
    (`round(step / 1024)`, at least one), so no two pool members can land on
    the same lattice square;
  * `spatial_cell_id` / `split_block_id` are opaque, tag-scoped strings, per
    the selection plan's boundary table - they are only ever compared for
    equality, never parsed.
"""
from __future__ import annotations

import math
from datetime import date

from data.aerial.corpus.candidate import CropCandidate
from data.aerial.corpus.lattice import CROP_SIZE_M, Cell, cell_bbox, crop_id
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
ORIGIN_X = 500_000.0
ORIGIN_Y = 5_100_000.0
DEFAULT_CRS = "EPSG:26915"


def lonlat_for(x: float, y: float, *, x0: float = ORIGIN_X,
               y0: float = ORIGIN_Y) -> tuple[float, float]:
    lat = ORIGIN_LAT + (y - y0) / _M_PER_DEG
    lon = ORIGIN_LON + (x - x0) / (_M_PER_DEG * math.cos(math.radians(ORIGIN_LAT)))
    return (lon, lat)


def cell_index(x: float, y: float) -> tuple[int, int]:
    """The crop-lattice square containing a projected point."""
    return (math.floor(x / CROP_SIZE_M), math.floor(y / CROP_SIZE_M))


def step_cells(step_m: float) -> int:
    """A requested spacing in metres, as a whole number of crop cells."""
    return max(1, int(round(step_m / CROP_SIZE_M)))


def make_provenance(**overrides) -> Provenance:
    fields = dict(
        source_id="us_naip", product_id="naip", route_id="pc_blob",
        tile_id="m_4409516_ne_15_060_20220714", native_window=(0, 0, 1707, 1707),
        level=None,
        transform=(0.6, 0.0, 500_000.0, 0.0, -0.6, 5_101_024.0),
        crs=DEFAULT_CRS, source_file_sha256="a" * 64,
        licence_ref="us_naip_pd_attrib@2026-07-29", route_rendered=False,
        delivered_gsd_m=0.6,
    )
    fields.update(overrides)
    return Provenance(**fields)


def make_candidate(**overrides) -> CropCandidate:
    """One candidate on the crop lattice.

    Position is given either as `ix`/`iy` lattice indices or as `x`/`y`
    projected metres (floored onto the lattice). `product_id` doubles as the
    crop id's product component, so distinct pools get distinct crop ids.
    """
    crs = overrides.pop("crs", DEFAULT_CRS)
    product_id = overrides.get("product_id", "naip")
    if "ix" in overrides or "iy" in overrides:
        ix = int(overrides.pop("ix", cell_index(ORIGIN_X, ORIGIN_Y)[0]))
        iy = int(overrides.pop("iy", cell_index(ORIGIN_X, ORIGIN_Y)[1]))
    else:
        x = float(overrides.pop("x", ORIGIN_X))
        y = float(overrides.pop("y", ORIGIN_Y))
        ix, iy = cell_index(x, y)
    cell = Cell(crs=crs, size_m=CROP_SIZE_M, ix=ix, iy=iy)
    bbox = cell_bbox(cell)
    cid = crop_id(product_id, cell)
    tag = overrides.pop("tag", product_id)
    centre_x = bbox[0] + CROP_SIZE_M / 2.0
    centre_y = bbox[1] + CROP_SIZE_M / 2.0

    fields = dict(
        crop_id=cid, source_id="us_naip", product_id=product_id,
        route_id="pc_blob", tile_id="tile_0000", block="naip", provider="usda",
        survey_id="naip_ia_2022", admin_region="US-IA", crs=crs,
        bbox=bbox,
        centroid_lonlat=lonlat_for(centre_x, centre_y),
        spatial_cell_id=f"{tag}:{ix * 1024 // 10_000}:{iy * 1024 // 10_000}",
        split_block_id=f"{tag}:{ix * 1024 // 20_000}:{iy * 1024 // 20_000}",
        geo_identity="g" * 64, canonical_crop_hash="c" * 64,
        native_gsd_m=0.6, delivered_gsd_m=0.6,
        acquired_start=date(2022, 7, 14), acquired_end=date(2022, 7, 14),
        acquired_precision="day", valid_fraction=1.0, qc_status="pass",
        qc_reasons=(), quality_score=0.9, dedup_group="d0",
        dedup_survivor=True, png_path=f"crops/{cid}.png",
        provenance=make_provenance(product_id=product_id, crs=crs),
        licence_ref="us_naip_pd_attrib@2026-07-29",
        route_rendered=False,
    )
    fields.update(overrides)
    return CropCandidate(**fields)


def make_pool(n: int, *, block: str = "naip", provider: str = "usda",
              prefix: str | None = None, x0: float = ORIGIN_X,
              y0: float = ORIGIN_Y, step: float = 3_072.0,
              per_row: int = 25, tile_size: int = 4,
              crs: str = DEFAULT_CRS, **overrides) -> tuple[CropCandidate, ...]:
    """A grid of `n` candidates `step` metres apart, snapped to the crop
    lattice. The 3072 m default (3 cells) keeps the pool clear of the 2 km
    separation cap; pass a smaller step to make that cap bind on purpose."""
    tag = prefix if prefix is not None else block
    stride = step_cells(step)
    ix0, iy0 = cell_index(x0, y0)
    out = []
    for i in range(n):
        col, row = i % per_row, i // per_row
        ix, iy = ix0 + col * stride, iy0 + row * stride
        out.append(make_candidate(
            block=block, provider=provider, product_id=tag, crs=crs,
            ix=ix, iy=iy, tag=tag,
            tile_id=f"{tag}_tile_{i // tile_size:04d}",
            **overrides))
    return tuple(out)
