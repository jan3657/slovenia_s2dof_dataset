"""Watermark detection tests (design §5.7, §8.1).

Synthetic imagery with and without rendered text stands in for the real
basemap.at levels, so the check is testable without the network.

    python -m pytest data/aerial/tests/test_watermark.py -v
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from data.aerial.probe.watermark import (
    WATERMARK_SCORE_THRESHOLD,
    check_watermark_by_level,
    detect_watermark,
)
from data.aerial.types import NativeRead, Provenance, Radiometry

RNG = np.random.default_rng(11)


def _rad():
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                      colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="jpeg")


def _prov(level):
    return Provenance(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      route_id=f"wmts_z{level}", tile_id="t", native_window=(0, 0, 512, 512),
                      level=level, transform=(0.2, 0, 0, 0, -0.2, 0), crs="EPSG:3857",
                      source_file_sha256=None, licence_ref="l@2026-07-29",
                      route_rendered=True, delivered_gsd_m=0.2)


def _scene(seed=0):
    """Textured pseudo-aerial imagery: smooth-ish blobs, no text."""
    r = np.random.default_rng(seed)
    base = r.integers(60, 170, (512, 512, 3), dtype=np.uint8)
    img = Image.fromarray(base).resize((128, 128)).resize((512, 512))
    return np.asarray(img)


def _with_watermark(px, text="2024"):
    img = Image.fromarray(px.copy())
    d = ImageDraw.Draw(img)
    for y in range(40, 512, 160):
        for x in range(40, 512, 160):
            d.text((x, y), text, fill=(210, 210, 210))
    return np.asarray(img)


def _with_strong_edges(px):
    """Roads, a roof outline and a field boundary: long, near-neutral,
    high-contrast strokes - the same two properties (neutral colour, high
    local contrast) that watermark ink has. Unlike watermark glyphs these
    are NOT thin/compact, and there are only a handful of them, not a
    lattice of repeats. A detector that keys on any high-contrast edge
    would trip on ordinary orthophoto content like this; this one must not.
    """
    img = Image.fromarray(px.copy())
    d = ImageDraw.Draw(img)
    d.line([(0, 100), (511, 140)], fill=(30, 30, 32), width=5)        # dark road
    d.line([(0, 400), (511, 380)], fill=(220, 218, 220), width=4)     # bright concrete road
    d.rectangle([150, 150, 350, 300], outline=(200, 200, 202), width=4)  # roof outline
    d.line([(250, 0), (300, 511)], fill=(40, 40, 40), width=3)        # field boundary
    return np.asarray(img)


def _read(px, level):
    return NativeRead(pixels=px, valid=np.ones(px.shape[:2], bool),
                      radiometry=_rad(), provenance=_prov(level))


def test_clean_scene_reports_no_watermark():
    assert detect_watermark(_read(_scene(1), 19))["has_watermark"] is False


def test_clean_scene_with_strong_edges_does_not_trip():
    """Roads/roofs/field boundaries are neutral and high-contrast, exactly
    like watermark ink - only lattice-repeated, thin, compact strokes
    should trip this detector, not a handful of long real-world edges."""
    out = detect_watermark(_read(_with_strong_edges(_scene(18)), 19))
    assert out["has_watermark"] is False
    assert out["score"] < WATERMARK_SCORE_THRESHOLD


def test_watermarked_scene_is_detected():
    px = _with_watermark(_scene(1))
    assert detect_watermark(_read(px, 17))["has_watermark"] is True


def test_watermark_score_is_higher_with_text_than_without():
    clean = detect_watermark(_read(_scene(2), 19))["score"]
    marked = detect_watermark(_read(_with_watermark(_scene(2)), 17))["score"]
    assert marked > clean


def test_difference_method_is_used_when_a_reference_is_supplied():
    base = _scene(3)
    out = detect_watermark(_read(_with_watermark(base), 17), reference=_read(base, 19))
    assert out["method"] == "difference"
    assert out["has_watermark"] is True


def test_difference_method_reports_clean_when_images_match():
    base = _scene(4)
    out = detect_watermark(_read(base, 19), reference=_read(base, 20))
    assert out["method"] == "difference"
    assert out["has_watermark"] is False


def test_check_by_level_reports_the_clean_levels():
    """Reproduces the verified basemap.at pattern: z17-18 marked, z19-20 clean."""
    samples = {
        17: {"urban": _read(_with_watermark(_scene(5)), 17),
             "rural": _read(_with_watermark(_scene(6)), 17)},
        18: {"urban": _read(_with_watermark(_scene(7)), 18),
             "rural": _read(_with_watermark(_scene(8)), 18)},
        19: {"urban": _read(_scene(9), 19), "rural": _read(_scene(10), 19)},
        20: {"urban": _read(_scene(11), 20), "rural": _read(_scene(12), 20)},
    }
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"] == {17: True, 18: True, 19: False, 20: False}
    assert r.metrics["clean_levels"] == [19, 20]
    assert r.status == "pass"


def test_check_by_level_fails_when_no_level_is_clean():
    samples = {17: {"urban": _read(_with_watermark(_scene(13)), 17),
                    "rural": _read(_with_watermark(_scene(14)), 17)}}
    r = check_watermark_by_level(samples)
    assert r.status == "fail"
    assert r.metrics["clean_levels"] == []


def test_a_level_is_dirty_if_any_aoi_shows_a_watermark():
    """Urban-only sampling would have missed this; both AOIs are required."""
    samples = {19: {"urban": _read(_scene(15), 19),
                    "rural": _read(_with_watermark(_scene(16)), 19)}}
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"][19] is True


def test_check_by_level_requires_both_urban_and_rural_samples():
    samples = {19: {"urban": _read(_scene(17), 19)}}
    r = check_watermark_by_level(samples)
    assert r.status == "fail"
    assert "rural" in r.detail
