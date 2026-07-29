"""Shape and invariant tests for the core aerial dataclasses.

    python -m pytest data/aerial/tests/test_types.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.types import (
    ACQUISITION_PRECISIONS, GridSpec, NativeRead, NativeRequest, Provenance,
    Radiometry, SourceTile, TargetRead,
)


def _radiometry(bands=("R", "G", "B")):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=bands,
                      colour_space="sRGB", scale=(1.0,) * len(bands),
                      offset=(0.0,) * len(bands), codec="jpeg")


def _provenance():
    return Provenance(source_id="us_naip", product_id="naip_visualization",
                      route_id="s3_cog", tile_id="m_1234", native_window=(0, 0, 4, 4),
                      level=None, transform=(0.6, 0.0, 0.0, 0.0, -0.6, 0.0),
                      crs="EPSG:26914", source_file_sha256=None,
                      licence_ref="us_naip_pd_attrib@2026-07-29",
                      route_rendered=False, delivered_gsd_m=0.6)


def test_native_read_accepts_matching_shapes():
    r = NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), bool),
                   radiometry=_radiometry(), provenance=_provenance())
    assert r.pixels.shape == (4, 4, 3)


def test_native_read_rejects_valid_mask_shape_mismatch():
    with pytest.raises(ValueError, match="valid mask"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((5, 5), bool),
                   radiometry=_radiometry(), provenance=_provenance())


def test_native_read_rejects_band_count_mismatch():
    with pytest.raises(ValueError, match="band_order"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), bool),
                   radiometry=_radiometry(bands=("R", "G")), provenance=_provenance())


def test_native_read_rejects_non_bool_valid_mask():
    with pytest.raises(ValueError, match="bool"):
        NativeRead(pixels=np.zeros((4, 4, 3), np.uint8), valid=np.ones((4, 4), np.uint8),
                   radiometry=_radiometry(), provenance=_provenance())


def test_types_are_frozen():
    g = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0),
                 width=1024, height=1024, gsd_m=1.0)
    with pytest.raises(Exception):
        g.width = 2048  # type: ignore[misc]


def test_source_tile_precision_must_be_known():
    with pytest.raises(ValueError, match="acquired_precision"):
        SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                   tile_crs="EPSG:3857", native_gsd_m=0.29,
                   acquired_start=date(2024, 5, 1), acquired_end=date(2024, 5, 1),
                   acquired_precision="fortnight", href="https://x")


def test_source_tile_accepts_every_declared_precision():
    for p in ACQUISITION_PRECISIONS:
        t = SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                       tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                       acquired_end=None, acquired_precision=p, href="https://x")
        assert t.acquired_precision == p


def test_target_read_validates_shapes():
    grid = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0),
                    width=2, height=2, gsd_m=1.0)
    with pytest.raises(ValueError, match="grid"):
        TargetRead(pixels=np.zeros((3, 3, 3), np.uint8), valid=np.ones((3, 3), bool),
                   grid=grid, provenances=(_provenance(),))


def test_native_request_rejects_nonpositive_gsd():
    tile = SourceTile(source_id="s", product_id="p", tile_id="t", bbox=(0, 0, 1, 1),
                      tile_crs="EPSG:3857", native_gsd_m=0.29, acquired_start=None,
                      acquired_end=None, acquired_precision="range", href="https://x")
    with pytest.raises(ValueError, match="delivered_gsd_m"):
        NativeRequest(tile=tile, bbox_native=(0, 0, 1, 1), delivered_gsd_m=0.0, level=None)
