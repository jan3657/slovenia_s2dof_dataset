"""Pure core for the s2stack_v1.0 sidecar (spec §2.2, §5): stored-grid
construction, crop-local cloud statistics, the BOA-offset rule, and a
deterministic NPZ writer so rebuilt payloads reproduce their checksums
(spec §15 determinism).
"""
from __future__ import annotations

import datetime
import io
import zipfile
from pathlib import Path

import numpy as np
from affine import Affine
from pyproj import Transformer

VERSION = "s2stack_v1.0"
CLOUD_MAX = 0.35            # §5.2, never relaxed
MIN_COVERAGE = 0.90         # build param: valid frame needs this data share
SEARCH_HALF_WINDOW_DAYS = 270
S2_EPOCH = datetime.date(2015, 6, 27)   # §5.5

BANDS_10M = ("B02", "B03", "B04", "B08")
BANDS_20M = ("B05", "B06", "B07", "B8A", "B11", "B12")
ANCHOR_MMDD = ((1, 15), (4, 15), (7, 15), (10, 15))   # §5.1 seasonal anchors
# A seasonal anchor further than half a season from its DOY stops being
# seasonal context; beyond this the slot is masked (build param, recorded
# in the manifest — spec §5.1 leaves the bound to the build).
ANCHOR_MAX_DOY_DIST = 45

GRID10_PX = 128             # 1024 m footprint + 128 m margin per side @10 m
GRID20_PX = 64

# SCL classes: 0 nodata, 3 cloud shadow, 8 cloud medium, 9 cloud high,
# 10 thin cirrus. Shadow counts toward the crop-local cloud fraction.
SCL_NODATA = 0
SCL_CLOUDY = (3, 8, 9, 10)

# Sentinel-2 processing baselines >= 04.00 ship DN with a +1000 radiometric
# offset; the loader subtracts it (reflectance = (DN + offset) / 10000).
BOA_OFFSET_BASELINE = 4.0
BOA_ADD_OFFSET = -1000


def s2_window(bbox: tuple[float, float, float, float], crop_crs: str,
              s2_crs: str) -> tuple[Affine, Affine]:
    """The stored 10 m / 20 m grids for a crop, in the granule's UTM CRS.

    Centred on the reprojected crop-footprint centre, origin snapped to the
    20 m UTM lattice (granule origins are multiples of 60 m, so both the
    10 m and 20 m stored grids are then pixel-aligned copies of the granule
    lattices — no resampling). Both grids share the origin; 128 px @10 m ==
    64 px @20 m == 1280 m, the 1024 m footprint plus the §2.2 margin.
    """
    west, south, east, north = bbox
    cx, cy = (west + east) / 2.0, (south + north) / 2.0
    if crop_crs != s2_crs:
        tr = Transformer.from_crs(crop_crs, s2_crs, always_xy=True)
        cx, cy = tr.transform(cx, cy)
    half = GRID10_PX * 10 / 2
    left = np.floor((cx - half) / 20.0) * 20.0
    top = np.ceil((cy + half) / 20.0) * 20.0
    t10 = Affine(10.0, 0.0, left, 0.0, -10.0, top)
    t20 = Affine(20.0, 0.0, left, 0.0, -20.0, top)
    return t10, t20


def cloud_stats(scl_win: np.ndarray) -> tuple[float, float]:
    """(cloud_frac, coverage_frac) over the crop window from crop-local SCL
    (§5.2 — scene-level metadata is never used for admissibility)."""
    total = scl_win.size
    valid = int((scl_win != SCL_NODATA).sum())
    if valid == 0:
        return 1.0, 0.0
    cloudy = int(np.isin(scl_win, SCL_CLOUDY).sum())
    return cloudy / valid, valid / total


def boa_offset(baseline: str | None) -> int:
    """§5.3: numeric offset recorded per frame; applied by the loader."""
    if not baseline:
        return 0
    try:
        value = float(baseline)
    except ValueError:
        return 0
    return BOA_ADD_OFFSET if value >= BOA_OFFSET_BASELINE else 0


def deterministic_savez(path: Path | str, **arrays) -> None:
    """np.savez_compressed with fixed zip timestamps and sorted member
    order: identical inputs produce byte-identical archives (§15)."""
    path = Path(path)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(arrays):
            buf = io.BytesIO()
            np.save(buf, np.asarray(arrays[name]), allow_pickle=False)
            info = zipfile.ZipInfo(f"{name}.npy",
                                   date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, buf.getvalue())
