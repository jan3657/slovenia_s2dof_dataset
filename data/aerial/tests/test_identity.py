"""Tests for the four content identifiers (design §7.3).

Each identifier has a stated invariance; these tests pin both what it IS and
what it is NOT invariant to.

    python -m pytest data/aerial/tests/test_identity.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np

from data.aerial.identity import (
    canonical_crop_hash, canonical_native_window_hash, geo_identity, source_file_sha256,
)
from data.aerial.types import GridSpec, NativeRead, Provenance, Radiometry, TargetRead

RNG = np.random.default_rng(0)


def _rad(band_order=("R", "G", "B"), codec="jpeg", nodata=None):
    return Radiometry(dtype="uint8", bit_depth=8, nodata=nodata, band_order=band_order,
                      colour_space="sRGB", scale=(1.0,) * len(band_order),
                      offset=(0.0,) * len(band_order), codec=codec)


def _prov(**kw):
    base = dict(source_id="s", product_id="p", route_id="r", tile_id="t",
                native_window=(0, 0, 8, 8), level=None,
                transform=(1.0, 0, 0, 0, -1.0, 0), crs="EPSG:3857",
                source_file_sha256=None, licence_ref="l@2026-07-29",
                route_rendered=False, delivered_gsd_m=0.2)
    base.update(kw)
    return Provenance(**base)


def _read(pixels, valid=None, rad=None, prov=None):
    valid = np.ones(pixels.shape[:2], bool) if valid is None else valid
    return NativeRead(pixels=pixels, valid=valid, radiometry=rad or _rad(),
                      provenance=prov or _prov())


def test_source_file_sha256_is_plain_content_hash():
    assert source_file_sha256(b"abc") == source_file_sha256(b"abc")
    assert source_file_sha256(b"abc") != source_file_sha256(b"abd")
    assert len(source_file_sha256(b"abc")) == 64


def test_native_hash_is_stable_across_identical_pixels():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    assert canonical_native_window_hash(_read(px)) == canonical_native_window_hash(_read(px.copy()))


def test_native_hash_ignores_provenance_metadata():
    """Container/metadata changes that leave pixels identical must not change it."""
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    a = _read(px, prov=_prov(source_file_sha256="deadbeef"))
    b = _read(px, prov=_prov(source_file_sha256="cafebabe", tile_id="other"))
    assert canonical_native_window_hash(a) == canonical_native_window_hash(b)


def test_native_hash_changes_when_pixels_change():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    px2 = px.copy()
    px2[0, 0, 0] = (int(px2[0, 0, 0]) + 1) % 256
    assert canonical_native_window_hash(_read(px)) != canonical_native_window_hash(_read(px2))


def test_native_hash_does_NOT_survive_lossy_reencode():
    """Design §7.3: this is the documented limitation, not a defect."""
    from io import BytesIO

    from PIL import Image
    px = RNG.integers(0, 255, (32, 32, 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(px).save(buf, format="JPEG", quality=85)
    reencoded = np.asarray(Image.open(BytesIO(buf.getvalue())).convert("RGB"))
    assert canonical_native_window_hash(_read(px)) != canonical_native_window_hash(_read(reencoded))


def test_native_hash_distinguishes_band_order():
    px = RNG.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    a = _read(px, rad=_rad(band_order=("R", "G", "B")))
    b = _read(px, rad=_rad(band_order=("B", "G", "R")))
    assert canonical_native_window_hash(a) != canonical_native_window_hash(b)


def test_native_hash_normalises_nodata_to_sentinel():
    """Two reads whose only difference is the nodata fill value hash the same
    once invalid pixels are replaced by the sentinel."""
    px_a = np.full((4, 4, 3), 7, np.uint8)
    px_b = np.full((4, 4, 3), 200, np.uint8)
    valid = np.zeros((4, 4), bool)
    valid[0, 0] = True
    px_a[0, 0] = px_b[0, 0] = 42
    assert canonical_native_window_hash(_read(px_a, valid)) == \
           canonical_native_window_hash(_read(px_b, valid))


def test_crop_hash_depends_on_grid():
    px = RNG.integers(0, 255, (4, 4, 3), dtype=np.uint8)
    valid = np.ones((4, 4), bool)
    g1 = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    g2 = GridSpec(crs="EPSG:25833", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    t1 = TargetRead(pixels=px, valid=valid, grid=g1, provenances=(_prov(),))
    t2 = TargetRead(pixels=px, valid=valid, grid=g2, provenances=(_prov(),))
    assert canonical_crop_hash(t1) != canonical_crop_hash(t2)


def test_crop_hash_ignores_which_provenances_contributed():
    px = RNG.integers(0, 255, (4, 4, 3), dtype=np.uint8)
    valid = np.ones((4, 4), bool)
    g = GridSpec(crs="EPSG:3794", transform=(1.0, 0, 0, 0, -1.0, 0), width=4, height=4, gsd_m=1.0)
    a = TargetRead(pixels=px, valid=valid, grid=g, provenances=(_prov(),))
    b = TargetRead(pixels=px, valid=valid, grid=g, provenances=(_prov(tile_id="x"), _prov(tile_id="y")))
    assert canonical_crop_hash(a) == canonical_crop_hash(b)


def test_geo_identity_is_pixel_independent_and_provider_independent():
    """Same ground, same date, two providers -> one identity (design §7.3)."""
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2023, 4, 12), date(2023, 4, 12))
    b = geo_identity("EPSG:3794", (500000.4, 100000.3, 501024.2, 101024.1),
                     date(2023, 4, 12), date(2023, 4, 12))
    assert a == b


def test_geo_identity_separates_different_dates():
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2023, 4, 12), date(2023, 4, 12))
    b = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0),
                     date(2024, 4, 12), date(2024, 4, 12))
    assert a != b


def test_geo_identity_separates_distant_footprints():
    a = geo_identity("EPSG:3794", (500000.0, 100000.0, 501024.0, 101024.0), None, None)
    b = geo_identity("EPSG:3794", (600000.0, 100000.0, 601024.0, 101024.0), None, None)
    assert a != b


def test_geo_identity_separates_different_crs():
    box = (500000.0, 100000.0, 501024.0, 101024.0)
    assert geo_identity("EPSG:3794", box, None, None) != geo_identity("EPSG:25833", box, None, None)
