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
