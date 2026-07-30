"""Watermark detection tests (design §5.7, §8.1, parent spec §9).

The question this battery asks is NOT "does this image look watermarked?"
- that question is not answerable, and three previous attempts died on it,
because ordinary ground (housing estates, orchards, orderly field patterns,
street grids) is periodic and structured and out-scores real watermarks on
any single-image periodicity/structure statistic.

The question asked here is:

    does anything persist at a fixed position *relative to the tile grid*
    across many different pieces of ground?

A burned-in watermark does. Ground does not: tile-relative pixel (30, 200)
is a different roof, field or road in every tile. So the adversarial
negatives below (periodic ground with the lattice phase randomised per
tile, and periodic ground whose pitch divides the tile size) are exactly
the cases that killed the single-image detectors, and they must land in the
null band here.

Everything is synthesised in memory - no network.

    python -m pytest data/aerial/tests/test_watermark.py -v -s
"""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from data.aerial.probe.watermark import (
    MIN_CLEAN_AOIS,
    MIN_STACK_TILES,
    WATERMARK_SCORE_THRESHOLD,
    check_watermark_by_level,
    detect_watermark_stack,
)
from data.aerial.types import NativeRead, Provenance, Radiometry

TILE = 256
N_TILES = 48


# --------------------------------------------------------------------------
# synthetic ground and watermarks
# --------------------------------------------------------------------------
def _font():
    try:
        return ImageFont.load_default(size=15)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _smooth_ground(rng: np.random.Generator, size: int = TILE) -> np.ndarray:
    """Class (a): clean smooth ground - low-frequency blobs plus grain."""
    coarse = rng.integers(45, 195, (16, 16, 3)).astype(np.uint8)
    img = np.asarray(Image.fromarray(coarse).resize((size, size), Image.BICUBIC))
    out = img.astype(np.float64) + rng.normal(0.0, 7.0, (size, size, 3))
    return np.clip(out, 0, 255)


def _periodic_ground(rng: np.random.Generator, pitch: int, size: int = TILE) -> np.ndarray:
    """Clean *periodic* ground: a housing-estate / orchard lattice.

    The lattice phase is randomised per tile, which is the realistic case -
    a real estate is not registered to the Web Mercator tile grid.
    """
    img = Image.fromarray(_smooth_ground(rng, size).astype(np.uint8))
    d = ImageDraw.Draw(img)
    ox, oy = (int(v) for v in rng.integers(0, pitch, 2))
    roof = tuple(int(v) for v in rng.integers(140, 235, 3))
    kerb = tuple(int(v) for v in rng.integers(150, 215, 3))
    half = max(3, pitch // 2)
    for y in range(oy - pitch, size + pitch, pitch):
        d.line([(0, y), (size, y)], fill=kerb, width=2)          # street grid
        for x in range(ox - pitch, size + pitch, pitch):
            d.rectangle([x, y, x + half, y + half], fill=roof, outline=(45, 45, 48))
    for x in range(ox - pitch, size + pitch, pitch):
        d.line([(x, 0), (x, size)], fill=kerb, width=2)
    return np.asarray(img).astype(np.float64)


def _periodic_ground_locked(rng: np.random.Generator, pitch: int, size: int = TILE) -> np.ndarray:
    """Physically unrealistic worst case: lattice pitch divides the tile size
    AND the phase is locked to the tile grid in every tile. Reported, not
    asserted - see the score table."""
    img = Image.fromarray(_smooth_ground(rng, size).astype(np.uint8))
    d = ImageDraw.Draw(img)
    roof = tuple(int(v) for v in rng.integers(140, 235, 3))
    half = max(3, pitch // 2)
    for y in range(0, size, pitch):
        for x in range(0, size, pitch):
            d.rectangle([x, y, x + half, y + half], fill=roof, outline=(45, 45, 48))
    return np.asarray(img).astype(np.float64)


def _watermark_alpha(size: int = TILE) -> np.ndarray:
    """Ink coverage of a flight-year label + logo, at fixed tile-relative
    positions - the same positions in every tile, which is the whole point."""
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    f = _font()
    d.text((14, size - 30), "(c) 2024 GeoOrtho", fill=255, font=f)
    d.text((size - 74, 16), "2024", fill=255, font=f)
    d.line([(14, size - 12), (128, size - 12)], fill=255, width=2)
    return np.asarray(mask).astype(np.float64) / 255.0


_ALPHA_MASK = _watermark_alpha()


def _stamp(px: np.ndarray, alpha: float, ink: float = 238.0) -> np.ndarray:
    a = (_ALPHA_MASK * alpha)[..., None]
    return np.clip(px * (1.0 - a) + ink * a, 0, 255)


def _rendered_cache_artefacts(px: np.ndarray, quality: int = 40) -> np.ndarray:
    """The two things a real WMTS cache burns in at a fixed tile-relative
    position and a watermark detector must NOT mistake for a mark: JPEG's
    8x8 DCT block grid (8 divides the tile size, so the blocking lattice is
    perfectly tile-registered) and a resampling seam in the edge pixels."""
    px = px.copy()
    for edge in (slice(0, 2), slice(-2, None)):
        px[edge, :, :] = np.clip(px[edge, :, :] + 60.0, 0, 255)
        px[:, edge, :] = np.clip(px[:, edge, :] + 60.0, 0, 255)
    buf = io.BytesIO()
    Image.fromarray(px.astype(np.uint8)).save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return np.asarray(Image.open(buf).convert("RGB")).astype(np.float64)


# --------------------------------------------------------------------------
# NativeRead plumbing
# --------------------------------------------------------------------------
def _rad():
    return Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                      colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="jpeg")


def _prov(level: int, tile_id: str, size: int = TILE):
    return Provenance(source_id="at_basemap", product_id="bmaporthofoto30cm",
                      route_id=f"wmts_z{level}", tile_id=tile_id,
                      native_window=(0, 0, size, size), level=level,
                      transform=(0.2, 0, 0, 0, -0.2, 0), crs="EPSG:3857",
                      source_file_sha256=None, licence_ref="l@2026-07-29",
                      route_rendered=True, delivered_gsd_m=0.2)


def _read(px: np.ndarray, level: int, tile_id: str) -> NativeRead:
    px = np.ascontiguousarray(px.astype(np.uint8))
    return NativeRead(pixels=px, valid=np.ones(px.shape[:2], bool),
                      radiometry=_rad(), provenance=_prov(level, tile_id, px.shape[0]))


def _stack(kind: str, seed: int, n: int = N_TILES, level: int = 17,
           alpha: float = 0.0, artefacts: bool = False) -> list[NativeRead]:
    """Build a stack of `n` tiles, each over different ground."""
    rng = np.random.default_rng(seed)
    reads = []
    for i in range(n):
        if kind == "smooth":
            px = _smooth_ground(rng)
        elif kind == "periodic":
            px = _periodic_ground(rng, pitch=37)
        elif kind == "periodic_divisor":
            px = _periodic_ground(rng, pitch=32)
        elif kind == "periodic_locked":
            px = _periodic_ground_locked(rng, pitch=32)
        else:
            raise AssertionError(kind)
        if alpha > 0:
            px = _stamp(px, alpha)
        if artefacts:
            px = _rendered_cache_artefacts(px)
        reads.append(_read(px, level, f"{kind}/{level}/{i}"))
    return reads


# --------------------------------------------------------------------------
# the five classes the brief requires, scored
# --------------------------------------------------------------------------
CLASSES = {
    "a_clean_smooth": dict(kind="smooth", seed=101, alpha=0.0, positive=False),
    "b_clean_periodic_random_phase": dict(kind="periodic", seed=102, alpha=0.0, positive=False),
    "c_clean_periodic_pitch_divides_tile": dict(kind="periodic_divisor", seed=103, alpha=0.0,
                                                positive=False),
    "d_watermarked": dict(kind="periodic", seed=104, alpha=0.80, positive=True),
    "e_faint_watermark": dict(kind="periodic", seed=105, alpha=0.18, positive=True),
    "g_clean_periodic_jpeg_and_tile_seam": dict(kind="periodic", seed=107, alpha=0.0,
                                                positive=False, artefacts=True),
}


def _score(spec: dict) -> dict:
    return detect_watermark_stack(_stack(spec["kind"], spec["seed"], alpha=spec["alpha"],
                                         artefacts=spec.get("artefacts", False)))


@pytest.fixture(scope="module")
def score_table() -> dict[str, dict]:
    table = {name: _score(spec) for name, spec in CLASSES.items()}
    table["f_periodic_locked_phase_informational"] = detect_watermark_stack(
        _stack("periodic_locked", 106))
    print("\n\n  class                                  score   low_var_frac  verdict")
    print("  " + "-" * 68)
    for name, out in table.items():
        print(f"  {name:38s} {out['score']:7.3f} {out['low_variance_fraction']:11.4f}"
              f"   {'WATERMARK' if out['has_watermark'] else 'clean'}")
    print()
    return table


# --------------------------------------------------------------------------
# per-class acceptance
# --------------------------------------------------------------------------
def test_clean_smooth_stack_is_clean(score_table):
    out = score_table["a_clean_smooth"]
    assert out["has_watermark"] is False, out


def test_clean_periodic_ground_with_random_phase_is_clean(score_table):
    """The case that killed all three previous attempts: a housing estate is
    periodic and structured, but at tile-relative (30, 200) it is a different
    roof in every tile, so it cannot survive the stack."""
    out = score_table["b_clean_periodic_random_phase"]
    assert out["has_watermark"] is False, out


def test_clean_periodic_ground_whose_pitch_divides_the_tile_is_clean(score_table):
    """Pitch 32 divides the 256 px tile - a Fourier/periodicity detector's
    worst case. Random phase still destroys it across the stack."""
    out = score_table["c_clean_periodic_pitch_divides_tile"]
    assert out["has_watermark"] is False, out


def test_rendered_cache_artefacts_are_not_mistaken_for_a_watermark(score_table):
    """JPEG's 8x8 block grid IS tile-registered (8 divides the tile size) and
    the edge seam IS at a fixed tile-relative position, so both are genuinely
    persistent - but neither is a watermark. Blocking averages out because its
    sign follows the content; the seam is cropped."""
    out = score_table["g_clean_periodic_jpeg_and_tile_seam"]
    assert out["has_watermark"] is False, out


def test_watermarked_stack_is_detected(score_table):
    out = score_table["d_watermarked"]
    assert out["has_watermark"] is True, out


def test_faint_watermarked_stack_is_detected(score_table):
    out = score_table["e_faint_watermark"]
    assert out["has_watermark"] is True, out


def test_the_two_classes_separate_with_a_margin(score_table):
    """The chosen threshold must sit strictly between the classes, with the
    faint positive and the worst clean-periodic negative on opposite sides."""
    negatives = [score_table[n]["score"] for n, s in CLASSES.items() if not s["positive"]]
    positives = [score_table[n]["score"] for n, s in CLASSES.items() if s["positive"]]
    worst_negative, weakest_positive = max(negatives), min(positives)
    assert worst_negative < WATERMARK_SCORE_THRESHOLD < weakest_positive, (
        f"threshold {WATERMARK_SCORE_THRESHOLD} does not separate "
        f"negatives<={worst_negative:.3f} from positives>={weakest_positive:.3f}")
    assert weakest_positive > 2.0 * worst_negative, (
        f"margin too thin: negatives<={worst_negative:.3f}, "
        f"positives>={weakest_positive:.3f}")


def test_watermark_scores_above_clean_periodic_ground(score_table):
    """The specific inversion that demolished the previous attempts:
    orchards/housing estates scoring above real watermarks."""
    for clean in ("b_clean_periodic_random_phase", "c_clean_periodic_pitch_divides_tile"):
        for marked in ("d_watermarked", "e_faint_watermark"):
            assert score_table[marked]["score"] > score_table[clean]["score"], (
                f"{clean} out-scored {marked}")


# --------------------------------------------------------------------------
# the statistic really is tile-relative persistence
# --------------------------------------------------------------------------
def test_destroying_the_tile_registration_destroys_the_score():
    """Same watermarked pixels, same glyphs, same ground - but each tile
    rolled by a random offset so the mark no longer sits at a fixed
    tile-relative position. If the score survives that, the detector is
    keying on glyph-like content, not on persistence."""
    reads = _stack("periodic", 104, alpha=0.80)
    registered = detect_watermark_stack(reads)["score"]
    rng = np.random.default_rng(7)
    rolled = [
        _read(np.roll(r.pixels, tuple(int(v) for v in rng.integers(20, TILE - 20, 2)), (0, 1)),
              17, r.provenance.tile_id)
        for r in reads
    ]
    out = detect_watermark_stack(rolled)
    assert out["has_watermark"] is False, out
    assert out["score"] < registered / 5.0, (out["score"], registered)


def test_localisation_points_at_the_watermark(score_table):
    """The mark is stamped at the bottom-left and top-right; the reported
    location must land on ink, not on empty tile."""
    top, left, bottom, right = score_table["d_watermarked"]["location"]
    assert _ALPHA_MASK[top:bottom, left:right].sum() > 0.0


def test_clean_stacks_report_no_location(score_table):
    assert score_table["a_clean_smooth"]["location"] is None


# --------------------------------------------------------------------------
# the tile grid is asserted a priori, never fitted
# --------------------------------------------------------------------------
def test_reads_that_are_not_whole_aligned_tiles_are_rejected():
    """The tile grid comes from the WMTS tile size, declared in provenance.
    A read that is not a whole aligned tile has no defined tile-relative
    coordinate system, and the detector must refuse it rather than infer
    the phase from the pixels."""
    reads = _stack("smooth", 201)
    bad = NativeRead(pixels=reads[0].pixels, valid=reads[0].valid,
                     radiometry=reads[0].radiometry,
                     provenance=Provenance(**{**reads[0].provenance.__dict__,
                                              "native_window": (37, 12, 293, 268)}))
    with pytest.raises(ValueError, match="whole aligned tile"):
        detect_watermark_stack([bad] + reads[1:])


def test_mismatched_tile_sizes_are_rejected():
    reads = _stack("smooth", 202)
    small = _read(_smooth_ground(np.random.default_rng(1), 128), 17, "odd")
    with pytest.raises(ValueError, match="same tile size"):
        detect_watermark_stack(reads[:-1] + [small])


def test_a_stack_below_the_minimum_is_rejected():
    with pytest.raises(ValueError, match="at least"):
        detect_watermark_stack(_stack("smooth", 203, n=MIN_STACK_TILES - 1))


def test_repeating_the_same_ground_is_rejected():
    """N copies of one tile persist perfectly and would score as a certain
    watermark. Distinct ground is a precondition, not an outcome."""
    one = _stack("smooth", 204, n=1)[0]
    dupes = [_read(one.pixels, 17, one.provenance.tile_id) for _ in range(N_TILES)]
    with pytest.raises(ValueError, match="distinct"):
        detect_watermark_stack(dupes)


# --------------------------------------------------------------------------
# check_watermark_by_level contract
# --------------------------------------------------------------------------
def _samples(level: int, alpha: float, seed: int, n_aois: int = MIN_CLEAN_AOIS
             ) -> dict[str, list[NativeRead]]:
    """`urban` and `rural` are mandatory; the rest are the extra independent
    stacks a CLEAN certification now requires. Two stacks are enough to
    condemn a level but not to clear one - the basemap.at z18 mark sits on
    only ~6% of tiles, so a two-stack sample that misses every marked tile
    would otherwise certify a watermarked level clean (measured 2026-07-30)."""
    out = {"urban": _stack("periodic", seed, level=level, alpha=alpha),
           "rural": _stack("smooth", seed + 500, level=level, alpha=alpha)}
    for i in range(max(0, n_aois - 2)):
        out[f"aoi{i}"] = _stack("periodic" if i % 2 else "smooth",
                                seed + 900 + 17 * i, level=level, alpha=alpha)
    return out


def test_check_by_level_reports_the_clean_levels():
    """Reproduces the verified basemap.at pattern: z17-18 marked, z19-20
    clean. `pass` must be reachable and `clean_levels` must be non-empty -
    a check that can only ever fail certifies nothing.

    Re-pointed 2026-07-30: clearing a level now needs MIN_CLEAN_AOIS
    independent stacks, so `_samples` supplies them. The assertions are
    unchanged; only the amount of evidence demanded went up."""
    samples = {17: _samples(17, 0.80, 301), 18: _samples(18, 0.80, 302),
               19: _samples(19, 0.0, 303), 20: _samples(20, 0.0, 304)}
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"] == {17: True, 18: True, 19: False, 20: False}
    assert r.metrics["clean_levels"] == [19, 20]
    assert r.status == "pass"


def test_check_by_level_fails_when_no_level_is_clean():
    r = check_watermark_by_level({17: _samples(17, 0.80, 305)})
    assert r.status == "fail"
    assert r.metrics["clean_levels"] == []


def test_a_level_is_dirty_if_any_aoi_shows_a_watermark():
    """Urban-only sampling would have missed this; both AOIs are required."""
    samples = {19: {"urban": _stack("periodic", 306, level=19),
                    "rural": _stack("smooth", 307, level=19, alpha=0.80)}}
    r = check_watermark_by_level(samples)
    assert r.metrics["by_level"][19] is True


def test_check_by_level_requires_both_urban_and_rural_samples():
    r = check_watermark_by_level({19: {"urban": _stack("smooth", 308, level=19)}})
    assert r.status == "fail"
    assert "rural" in r.detail


def test_check_by_level_will_not_certify_a_level_from_one_tile():
    """A single read per AOI (the old, unsound single-image call shape) can
    no longer certify anything: it is recorded as unmeasured, never clean."""
    samples = {19: {"urban": _read(_smooth_ground(np.random.default_rng(9)), 19, "u"),
                    "rural": _read(_smooth_ground(np.random.default_rng(10)), 19, "r")}}
    r = check_watermark_by_level(samples)
    assert r.status == "fail"
    assert r.metrics["clean_levels"] == []
    assert r.metrics["unmeasured_levels"] == [19]
    assert "unmeasured" in r.detail or "stack" in r.detail


def test_check_by_level_records_the_score_for_every_measured_sample():
    samples = {19: _samples(19, 0.0, 309)}
    r = check_watermark_by_level(samples)
    # Every supplied stack must be scored, not just the two mandatory AOIs -
    # an unscored stack is evidence that was fetched and then thrown away.
    assert set(r.metrics["scores"]) == {f"19:{aoi}" for aoi in samples[19]}
    assert {"19:urban", "19:rural"} <= set(r.metrics["scores"])
    assert all(isinstance(v, float) for v in r.metrics["scores"].values())


# ── certifying CLEAN needs spatial coverage; detecting DIRTY does not ─────────
def _clean_stack(n=40, seed=0, level=19):
    """A stack of distinct ground with no persistent tile-relative structure."""
    return _stack("smooth", seed=seed, n=n, level=level)


def test_two_aois_cannot_certify_a_level_clean():
    """Measured on basemap.at 2026-07-30: the z18 flight-year label is carried
    by only ~6% of tiles (3/48 in the stack that detected it; 0/48 in a
    contiguous 1 km block). Two stacks that happen to miss every labelled tile
    would otherwise certify a watermarked route clean - a false negative that
    silently admits watermarked pixels."""
    samples = {19: {"urban": _clean_stack(seed=1), "rural": _clean_stack(seed=2)}}
    res = check_watermark_by_level(samples)
    assert res.status == "fail"
    assert 19 not in res.metrics["clean_levels"]
    assert 19 in res.metrics["unmeasured_levels"]


def test_enough_well_separated_stacks_can_certify_clean():
    samples = {19: {f"aoi{i}": _clean_stack(seed=100 + i) for i in range(MIN_CLEAN_AOIS)}}
    samples[19]["urban"] = _clean_stack(seed=90)
    samples[19]["rural"] = _clean_stack(seed=91)
    res = check_watermark_by_level(samples)
    assert res.status == "pass"
    assert 19 in res.metrics["clean_levels"]


def test_one_detection_is_enough_to_call_a_level_dirty():
    """Detection is positive evidence and needs no coverage minimum; only
    absence does. A single watermarked stack condemns the level even though
    that same number of stacks could not certify it clean."""
    stamped = []
    for i, r in enumerate(_clean_stack(seed=5, level=17)):
        px = r.pixels.copy()
        px[200:230, 180:240] = 250          # same tile-relative position every tile
        stamped.append(_read(px, 17, f"stamped/{i}"))
    samples = {17: {"urban": stamped, "rural": _clean_stack(seed=6, level=17)}}
    res = check_watermark_by_level(samples)
    assert res.metrics["by_level"].get(17) is True
    assert 17 not in res.metrics["clean_levels"]
