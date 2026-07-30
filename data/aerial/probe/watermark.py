"""Watermark detection, per pyramid level (design §5.7, §8.1, parent spec §9).

Watermarks are a route-and-level property, not a source property: basemap.at
burns a flight-year label into levels 17-18 and leaves 19-20 clean. A source
is rejected only if the level actually used for ingestion fails, so this check
must sample every candidate level in both urban and rural AOIs.

Why this is not a single-image problem
--------------------------------------
Three earlier detectors asked "does this image look watermarked?" - scoring a
single tile for periodicity, thin neutral strokes, or unusual structure. All
three were demolished the same way: **ordinary ground out-scored real
watermarks.** Housing estates, orchards, orderly field patterns and street
grids are periodic, high-contrast, near-neutral and repetitive. There is no
statistic of one image that separates a flight-year label from an orchard,
and no threshold on such a statistic that is worth writing down.

The question that *is* answerable
---------------------------------
    Does anything persist at a fixed position **relative to the tile grid**,
    across many different pieces of ground?

A burned-in watermark sits at the same tile-relative position in every tile
the renderer emits. Ground does not: tile-relative pixel (30, 200) is a
different roof, field or road in every tile. So we fetch N tiles at one level
over different, non-adjacent ground, stack them in tile-relative coordinates,
and ask whether averaging destroys the structure.

The statistic: persistence gain
-------------------------------
Let ``L_n`` be the luminance of tile *n* and ``h(.)`` a high-pass (image minus
its local mean). For N *independent* pieces of ground the high-pass energy of
the stack mean falls as 1/N, because independent detail averages out. So

    gain = N * energy(h(mean_n L_n)) / mean_n energy(h(L_n))

has expectation ~1.0 for clean ground **whatever that ground looks like** -
smooth, periodic, lattice-pitched to divide the tile size, it does not matter,
because a randomly-phased lattice is still independent from tile to tile. A
watermark, being identical in every tile, does not average out: its
contribution to the numerator is N times its contribution to the denominator,
so the gain rises far above 1.

The score is that ratio evaluated over a sliding window (a scan statistic), so
that a small label is not diluted by the whole tile; the window's null
distribution is calibrated on the clean classes in the test battery, and the
threshold is taken from the measured separation. The window position is only
used to *localise* the mark - the tile grid itself is asserted a priori from
the declared WMTS tile size in provenance, never fitted from the pixels.

A second, corroborating statistic is reported: the fraction of pixels whose
across-stack variance is far below the tile median. An opaque watermark makes
its own pixels nearly identical in every tile, which shows as anomalously low
across-stack variance. It is reported but not gated on, because an alpha-
blended mark only scales the variance by (1-alpha)^2 and a faint mark is
therefore invisible to it.

Preconditions (all enforced, all failures are hard)
---------------------------------------------------
* at least ``MIN_STACK_TILES`` tiles - the gain estimator is meaningless on a
  handful of tiles, and a single read can never certify a level;
* every read a whole, grid-aligned tile of the same size, so "tile-relative
  coordinate" means something;
* distinct tiles over distinct ground - N copies of one tile persist perfectly
  and would score as a certain watermark.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

import numpy as np
from scipy.ndimage import uniform_filter

from data.aerial.probe.checks import CheckResult
from data.aerial.types import NativeRead

REQUIRED_AOIS = ("urban", "rural")

# Chosen from the measured separation between the watermarked and the
# adversarial clean classes; see the score table in
# data/aerial/tests/test_watermark.py (run with -s) and the calibration in
# .superpowers/sdd/watermark-v4-report.md. Over ~150 synthesised clean stacks
# - smooth ground, periodic ground with randomised lattice phase, periodic
# ground whose pitch divides the tile size, each also with JPEG q40 block
# artefacts and a 2 px tile seam - the gain never exceeded 1.70. The weakest
# positive at N=48 (an alpha-0.18 label over busy periodic ground, JPEG'd)
# was 2.63. The threshold sits between them, placed nearer the null because
# a missed watermark admits watermarked imagery - the parent §9 violation
# this check exists to prevent - whereas a false positive only costs a level.
#
# SENSITIVITY IS A FUNCTION OF STACK SIZE. The null is N-invariant by
# construction, but a mark's gain grows roughly linearly in N, so the faintest
# detectable mark gets fainter as more tiles are stacked. Measured, over busy
# periodic ground: N=32 catches alpha >= ~0.20, N=48 alpha >= ~0.15, N=64
# alpha >= ~0.12. Below alpha ~0.08 the mark is inside the null band at every
# N tried, and this detector does not see it. `n_tiles` is reported so a
# reader can tell which sensitivity a given verdict actually bought.
WATERMARK_SCORE_THRESHOLD = 2.0

# A watermark is confined to a small part of the tile, so the gain is measured
# over a sliding window rather than the whole frame. 64 px on a 256 px tile is
# large enough that the null gain is tightly concentrated around 1 (roughly
# (64/9)^2 ~ 50 independent looks per window) and small enough that a
# corner label is not diluted by an order of magnitude.
SCAN_WINDOW_PX = 64
# High-pass radius: image minus its local mean. Larger than a glyph stroke,
# much smaller than the scan window.
HIGHPASS_WINDOW_PX = 9
# Rendered tile caches often show resampling seams in the outermost pixels of
# every tile, which *is* tile-relative persistent structure but is not a
# watermark. Drop a thin border rather than report it.
BORDER_CROP_PX = 4
# Below this the gain estimator has no denominator to speak of: a stack of
# blank/solid tiles is a broken fetch, not a clean level.
MIN_HIGHPASS_ENERGY = 1e-3
MIN_STACK_TILES = 32

# Certifying a level CLEAN needs spatial coverage; calling it DIRTY does not.
# Measured on basemap.at bmaporthofoto30cm, 2026-07-30: the z18 flight-year
# label is carried by only ~6% of tiles - 3 of 48 in the stack that detected
# it, 1 of 48 in a stack that scored 1.176 (clean), and 0 of 48 in a
# contiguous 1 km block, which scored 1.218 (clean). The same level over the
# same city therefore reads WATERMARK or clean depending purely on where the
# stack was taken. The detector is not the weak link - it fired on 6%
# contamination - the SAMPLING is. So one detection condemns a level, but
# absence of detection may only certify a level clean when enough
# independent, well-separated stacks agree.
MIN_CLEAN_AOIS = 6
# Corroborating statistic only: pixels whose across-stack variance is below
# this multiple of the tile's median across-stack variance.
LOW_VARIANCE_RATIO = 0.25


def _luminance(px: np.ndarray) -> np.ndarray:
    return px.astype(np.float64).mean(axis=2)


def _highpass(a: np.ndarray) -> np.ndarray:
    return a - uniform_filter(a, size=HIGHPASS_WINDOW_PX)


def _validate(reads: Sequence[NativeRead]) -> int:
    """Enforce the stack preconditions and return the asserted tile size.

    The tile size is taken from the declared WMTS window in provenance and
    checked against the pixels; it is never inferred from image content.
    """
    if len(reads) < MIN_STACK_TILES:
        raise ValueError(
            f"watermark stack needs at least {MIN_STACK_TILES} tiles over different "
            f"ground, got {len(reads)}")

    first = reads[0].pixels.shape[:2]
    for read in reads:
        if read.pixels.shape[:2] != first:
            raise ValueError(
                f"every tile in the stack must have the same tile size; got "
                f"{read.pixels.shape[:2]} alongside {first}")
        x0, y0, x1, y1 = read.provenance.native_window
        height, width = read.pixels.shape[:2]
        if (x0, y0, x1, y1) != (0, 0, width, height):
            raise ValueError(
                f"tile {read.provenance.tile_id!r} is not a whole aligned tile: declared "
                f"window {read.provenance.native_window} over {width}x{height} pixels. "
                "The tile-relative coordinate system comes from the declared tile grid; "
                "it is not fitted from the pixels.")

    tile_ids = {r.provenance.tile_id for r in reads}
    if len(tile_ids) != len(reads):
        raise ValueError(
            f"watermark stack must cover distinct tiles: {len(reads)} reads carry only "
            f"{len(tile_ids)} distinct tile ids")
    digests = {hashlib.sha256(np.ascontiguousarray(r.pixels).tobytes()).hexdigest()
               for r in reads}
    if len(digests) != len(reads):
        raise ValueError(
            f"watermark stack must cover distinct ground: {len(reads)} reads contain only "
            f"{len(digests)} distinct images")
    if first[0] != first[1]:
        raise ValueError(f"expected square WMTS tiles, got {first}")
    return int(first[0])


def detect_watermark_stack(reads: Sequence[NativeRead]) -> dict:
    """Score a stack of same-level tiles for tile-relative persistent content.

    `reads` must be tiles at one pyramid level covering different, non-adjacent
    ground. Returns the persistence gain (~1 for clean ground, >> 1 for a
    burned-in mark), a verdict against `WATERMARK_SCORE_THRESHOLD`, the
    corroborating low-variance fraction, and the location of the strongest
    persistent window when the verdict is positive.
    """
    reads = list(reads)
    tile_size = _validate(reads)

    crop = BORDER_CROP_PX if tile_size > 4 * BORDER_CROP_PX else 0
    sl = slice(crop, tile_size - crop) if crop else slice(None)
    lum = np.stack([_luminance(r.pixels)[sl, sl] for r in reads])
    n = lum.shape[0]

    # Per-tile high-pass: removes each tile's own brightness and low-frequency
    # content, leaving the detail whose persistence we are testing.
    detail = np.stack([_highpass(frame) for frame in lum])
    tile_energy = uniform_filter(np.mean(detail ** 2, axis=0), size=SCAN_WINDOW_PX)
    global_tile_energy = float(np.mean(detail ** 2))

    if global_tile_energy < MIN_HIGHPASS_ENERGY:
        raise ValueError(
            "stack has no high-frequency content at all (mean high-pass energy "
            f"{global_tile_energy:.3g}); these are blank or solid tiles, not imagery")

    # Stack mean in tile-relative coordinates, then the same high-pass. Ground
    # averages toward a flat field; a watermark survives.
    stacked = _highpass(lum.mean(axis=0))
    stack_energy = uniform_filter(stacked ** 2, size=SCAN_WINDOW_PX)

    floor = MIN_HIGHPASS_ENERGY + 1e-6 * global_tile_energy
    gain_map = n * stack_energy / np.maximum(tile_energy, floor)
    score = float(gain_map.max())
    global_gain = n * float(np.mean(stacked ** 2)) / global_tile_energy

    # Corroborating: across-stack variance per pixel, after removing each
    # tile's own mean brightness so that exposure differences do not masquerade
    # as ground variation.
    centred = lum - lum.mean(axis=(1, 2), keepdims=True)
    pixel_var = centred.var(axis=0)
    median_var = float(np.median(pixel_var))
    low_variance_fraction = (
        float(np.mean(pixel_var < LOW_VARIANCE_RATIO * median_var)) if median_var > 0 else 0.0)

    has_watermark = score > WATERMARK_SCORE_THRESHOLD
    location = None
    if has_watermark:
        row, col = np.unravel_index(int(np.argmax(gain_map)), gain_map.shape)
        half = SCAN_WINDOW_PX // 2
        top = int(np.clip(row - half, 0, tile_size)) + crop
        left = int(np.clip(col - half, 0, tile_size)) + crop
        location = (top, left,
                    min(top + SCAN_WINDOW_PX, tile_size),
                    min(left + SCAN_WINDOW_PX, tile_size))

    return {
        "has_watermark": has_watermark,
        "score": score,
        "global_gain": global_gain,
        "low_variance_fraction": low_variance_fraction,
        "n_tiles": n,
        "tile_size": tile_size,
        "location": location,
        "method": "tile_relative_stack_persistence",
    }


def _as_stack(value: NativeRead | Sequence[NativeRead]) -> list[NativeRead]:
    if isinstance(value, NativeRead):
        return [value]
    return list(value)


def check_watermark_by_level(
        samples: dict[int, dict[str, NativeRead | Sequence[NativeRead]]]) -> CheckResult:
    """Measure watermark presence at every sampled level, in both AOIs.

    Each AOI entry is a *stack* of at least `MIN_STACK_TILES` tiles over
    different ground at that level. A single `NativeRead` is accepted for
    call-site compatibility but can never certify anything: the level is
    recorded as unmeasured, and an unmeasured level is a failure, not a pass.

    A level is dirty if either AOI shows a watermark - urban-only sampling
    would have missed a mark that only shows up over open/rural ground (or
    vice versa). Omitting an AOI at a level is likewise a failure: an
    unmeasured level cannot be certified clean.
    """
    by_level: dict[int, bool] = {}
    scores: dict[str, float] = {}
    locations: dict[str, tuple[int, int, int, int]] = {}
    unmeasured: list[int] = []
    problems: list[str] = []

    for level in sorted(samples):
        aois = samples[level]
        level_ok = True
        for needed in REQUIRED_AOIS:
            if needed not in aois:
                problems.append(f"level {level}: no {needed} sample")
                level_ok = False

        dirty = False
        for label, value in sorted(aois.items()):
            stack = _as_stack(value)
            try:
                out = detect_watermark_stack(stack)
            except ValueError as exc:
                problems.append(f"level {level}/{label}: unmeasured, {exc}")
                level_ok = False
                continue
            scores[f"{level}:{label}"] = out["score"]
            if out["location"] is not None:
                locations[f"{level}:{label}"] = out["location"]
            dirty = dirty or out["has_watermark"]

        # Asymmetric on purpose: a detection is positive evidence and needs no
        # coverage minimum, but "we did not see one" is only meaningful in
        # proportion to how much ground was looked at.
        if level_ok and not dirty and len(aois) < MIN_CLEAN_AOIS:
            problems.append(
                f"level {level}: {len(aois)} stack(s) cannot certify clean; "
                f"at least {MIN_CLEAN_AOIS} independent, well-separated stacks are "
                f"required because the mark is sparse (~6% of tiles measured)")
            level_ok = False

        if level_ok:
            by_level[level] = dirty
        else:
            unmeasured.append(level)

    clean = [lvl for lvl, dirty in sorted(by_level.items()) if not dirty]
    metrics = {"by_level": by_level, "clean_levels": clean, "scores": scores,
               "locations": locations, "unmeasured_levels": unmeasured,
               "threshold": WATERMARK_SCORE_THRESHOLD,
               "stacks_per_level": {lvl: len(samples[lvl]) for lvl in sorted(samples)},
               "min_clean_aois": MIN_CLEAN_AOIS,
               "method": "tile_relative_stack_persistence"}

    if problems:
        return CheckResult("watermark_by_level", "fail",
                           "; ".join(problems) + " (both urban and rural need a stack of at "
                           f"least {MIN_STACK_TILES} tiles over different ground)",
                           metrics)
    if not clean:
        return CheckResult("watermark_by_level", "fail",
                           "every sampled level carries a watermark", metrics)
    return CheckResult("watermark_by_level", "pass",
                       f"clean levels: {clean}", metrics)
