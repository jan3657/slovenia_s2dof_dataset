"""Per-crop quality rejection (parent §9), one named check per reason.

Each check returns a `probe.checks.CheckResult` whose NAME IS THE REASON
STRING, so the reason list is `tuple(c.name for c in checks if c.status ==
"fail")` and a rejection can never be counted without being explained (design
§5 invariant 5).

Thresholds are set from measurement, in the same spirit as
`probe.checks.MAX_SATURATED_FRACTION`: legitimate high-contrast aerial imagery
- textured snow, a dim alpine valley, red soil, flat overcast light - must not
be thrown away, so a check fires only on the signature of a genuine defect.
Every constant below carries the two measured populations it separates and the
margin between them; `data/aerial/tests/test_corpus_qc.py` constructs both
populations, so moving a constant breaks a test rather than silently changing
the corpus.

Where the two populations do NOT separate - and for four of these checks they
measurably do not - the constant is placed at the geometric midpoint of the
closest measured pair and the overlap is written into `QC_GAPS` with its
numbers. A threshold with no stated margin is the defect this module is most
at risk of, and it has bitten this project three times.

Where the two populations do not EXIST - where every real crop scores
"positive" and the statistic is measuring something ubiquitous and harmless -
there is no threshold at all. The number is still measured and recorded, and
the reason it cannot be a gate is written into `QC_GAPS`. That is what
happened to `sharpening_halo` when it first met real imagery: see
`measure_sharpening_halo`. Tuning a threshold until crops pass is forbidden
on this project; retiring a gate that measurably separates nothing, in the
open and with its numbers, is not the same act.

Every threshold here was originally set on SYNTHETIC rasters. The 162 crops
of the first live run (data/aerial/corpus_smoke, six sources, 1024 px at
1.0 m) are the first real orthophoto imagery they have seen, and where a
constant or a statistic carries a "measured on real crops" note below, that
is the population meant.

WHAT THESE CHECKS DO NOT COVER (declared, not hidden - see `QC_GAPS`):

  * WATERMARKS / LABELS / OVERLAYS. Parent §9 lists them; no reliable detector
    exists after three failed attempts, and the failure is unresolved. It is
    also the wrong shape for this module: a watermark is a ROUTE-AND-LEVEL
    property, established once per route on real pixels by
    `data/aerial/probe/watermark.py`, not a per-crop property. Wave A admits
    only unrendered native routes, where the failure mode does not arise, so
    this does not block the pilot - but it does block ever admitting a
    rendered route on QC evidence alone. There is deliberately no check here
    that pretends otherwise.
  * ORTHORECTIFICATION, fully. `check_orthorectification` measures the
    georeferencing SHORTFALL - ground the crop asked for that the source did
    not deliver - which is the auditable part. Excess ground (a WMTS tile
    mosaic, a snapped COG window) is not an error and is not counted.
    Building lean and seam smear need a reference image and are not detected.
  * SHARPENING HALOS. Measured, never rejected. The statistic has no second
    population in real orthophotography - see `measure_sharpening_halo`.

Coverage is checked far more tightly here than `grid.resample`'s
`MIN_VALID_FRACTION` (0.5) floor: that floor is what stops a resample from
padding, whereas parent §9 rejects missing pixels outright. The relation
between the two is asserted by test, not left to comment.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import Sequence

import numpy as np
from scipy.ndimage import median_filter, sobel, uniform_filter

from data.aerial.probe.checks import CheckResult
from data.aerial.types import Provenance

QC_REASONS = (
    "missing_pixels", "source_border", "cloud", "shadow", "haze", "mosaic_seam",
    "severe_compression", "false_colour", "colour_failure",
    "oblique_imagery", "orthorectification_error",
)

QC_GAPS = (
    "watermarks / labels / overlays (parent §9): no reliable detector after three "
    "failed attempts; unresolved. It is a route-and-level property measured by "
    "data/aerial/probe/watermark.py, not a per-crop one, so no check lives here. "
    "Wave A uses only unrendered native routes, where the failure mode does not "
    "arise. No QC check depends on it.",
    "orthorectification errors (parent §9): only the georeferencing SHORTFALL is "
    "measured - ground the crop asked for that no contributing read delivered. A "
    "route that can only fetch whole tiles (WMTS) or whole native pixels (COG) "
    "delivers a superset, and that excess is invisible to this check by design; "
    "measured on real crops it runs to 68 m for nl_pdok. So a source whose "
    "transform is internally consistent but globally WRONG - every tile shifted "
    "the same way - is not detected here, only at probe time. Mosaicking widens "
    "that gap rather than closing it: the check now measures the UNION of the "
    "reads, so it sees ground no tile covers, but tiles that are individually "
    "mis-georeferenced by the SAME offset still tile the crop seamlessly and pass. "
    "Measured on the 242 crops of the first complete live run, the union left at "
    "most 0.1021 m uncovered (nz_linz) against a 1.0 m tolerance, and the internal "
    "tile boundaries of the 14 ch_swisstopo mosaics are radiometrically "
    "indistinguishable from ordinary scene lines (|diff| across the seam 0.61 to "
    "1.46x the scene median, every one under the scene's 99th percentile) - which "
    "is evidence the assembly is sound, not proof the absolute georeferencing is. "
    "Building lean and mosaic smear require a reference image and are not detected "
    "at all.",
    "false colour over unvegetated ground: check_false_colour separates CIR from "
    "RGB by the red/green correlation, which collapses only where near-infrared "
    "disagrees with visible red - i.e. over vegetation. Measured: mixing NIR "
    "towards the visible band lifts the correlation past the 0.30 threshold at a "
    "30% mix, so a wholly built-up or bare-rock CIR crop is NOT detected. Band "
    "order is asserted at probe time (probe.checks.check_pixel_semantics), which "
    "is where this failure is actually caught.",
    "strong colour failure vs vivid natural colour: the colour-cast populations "
    "overlap (worst legitimate scene 0.34, worst failure 0.54, no gap). The "
    "threshold is a judgement placed at the geometric midpoint, so a crop just "
    "either side of 0.45 may be misjudged in either direction. The other two "
    "colour-failure signatures - a constant band and a clipped band - do separate "
    "cleanly and are what the check mainly rests on.",
    "a frame edge filled entirely by one uniform surface (calm water, unbroken "
    "snow) quantises to constant 8-bit lines and reads as a burned-in border. "
    "Four consecutive full-width constant lines are required, which makes this "
    "rare, but it is a false-positive direction, not a false-negative one.",
    "featureless near-white ground counts as cloud. check_cloud fires on bright + "
    "neutral + textureless, and an unbroken snowfield, a large white roof or fresh "
    "concrete satisfies all three. Measured boundary: less than ~6 DN of local "
    "variation. Snow with real terrain texture (10 DN) is not affected, and parent "
    "§8's labelled snow imagery therefore survives, but a single crop cannot "
    "distinguish a featureless snowfield from cloud and this over-rejects it.",
    "haze is not separable from flat overcast light. Both lift the black point and "
    "crush contrast - that is the same optical effect - so the check only fires on "
    "the heavy end (measured contrast 42 DN) and admits the light end (64 DN). "
    "Correspondingly, snow below ~190 DN median luma with crushed contrast is "
    "rejected as haze. Both are deliberate, and both are contrast-continuum "
    "judgements rather than class separations.",
    "mosaic seams are detected only when axis-aligned, spanning the whole crop, "
    "and stepping by roughly 20 DN or more. Measured at 1024 px: a 25 DN seam "
    "registers a 20 DN half-frame shift and is caught; a 10 DN seam registers 6 DN "
    "and is missed. The floor is set by the tonal asymmetry between two halves of "
    "real content, ~5 DN. A diagonal seam is not detected at all. In the other "
    "direction, a genuine land-cover boundary that splits the crop into two large "
    "regions of different tone is INDISTINGUISHABLE from a seam by tone alone and "
    "would be rejected. That was expected to bite the NAIP block, whose section-line "
    "field boundaries are axis-aligned; measured on 162 real crops it does not - the "
    "seam count is 0 on every one of them, all 74 NAIP crops included. The check "
    "therefore has NO measured positive on real imagery, so its sensitivity is still "
    "known only from synthetic seams.",
    "severe compression is detected only where the JPEG 8-pixel grid survives into "
    "the delivered crop. Measured on a q10 frame: undownsampled 13.7 (caught), "
    "downsampled 2x 2.49 (borderline), 0.75x 1.65 and 0.6x 1.29 (both invisible). "
    "Since almost every Wave A route downsamples from finer native GSD to 1.0 m, "
    "this check will usually not fire in production even on a badly compressed "
    "source. Compression is properly a ROUTE property, established by "
    "probe.checks.check_overview_fidelity's PSNR classification; this check is a "
    "per-crop backstop for the aligned case, not the primary guard.",
    "sharpening halos (parent §9): NOT REJECTED, only measured. halo_ratio is "
    "reported per crop and nothing is refused on it. Measured on 162 real crops "
    "from six sources (first live run, 2026-07-30) the statistic is unimodal and "
    "continuous - min 0.025, p5 0.304, median 0.540, p95 0.639, max 0.661 - and "
    "correlates +0.665 with mean_gradient: it ranks scene CONTENT, not provider "
    "processing. The retired 0.45 threshold rejected 83% of real orthophoto "
    "imagery, including 16/16 es_pnoa and 33/34 si_dof; opened by eye the "
    "highest-scoring crops are dense town centres with no visible ringing and the "
    "lowest are woodland. The control settles it: unsharp-masking real crops moves "
    "halo_ratio by at most +0.158, against a between-scene spread of 0.636 on "
    "untouched imagery, so a featureless crop sharpened x2.5 measures 0.070 while "
    "an untouched town measures 0.661. No threshold on this statistic can separate "
    "sharpened from unsharpened real orthophotography, and provider sharpening is "
    "in any case normal delivery rather than the artefact parent §9 means. A "
    "detector would have to normalise the overshoot against the scene's own "
    "gradient distribution; none has been built, and there is no real positive in "
    "the pool to calibrate one against.",
)

# Parent §9 rejects missing pixels outright; 2% absorbs mask speckle at a
# resample boundary without admitting a real hole. Measured margin: a 10-pixel
# speckle in a 256x256 frame is 0.015% invalid, a 20-row band is 7.8% - the
# threshold sits ~500x above the speckle and ~4x below the real hole.
MAX_INVALID_FRACTION = 0.02

BORDER_RING_PX = 8
# A source border hugs the frame edge, so the OUTERMOST line is the statistic
# that separates it from speckle. Measured (n=256 and n=1024 alike): a nodata
# collar makes its edge line 100% invalid, while invalid speckle at the very
# limit `check_missing_pixels` tolerates (2% of the frame) reaches only ~3-4%
# on its worst edge line - a >12x margin either side of 0.5.
#
# The ring fraction alone cannot do this job: a 3-pixel collar on two edges is
# only 19% of an 8-pixel ring, so the 0.25 ring threshold passes an obvious
# border. The ring test is kept for the diffuse case (nodata spread over the
# whole collar rather than sitting on the outermost lines), where it fires at
# 25% against ~2% for uniform speckle.
#
# MEASURED ON REAL IMAGERY (162 crops, first live run): this is the one check
# of the four exercised on real data that needed NO change. It rejected 23
# crops, and all 23 have an outermost frame line that is 100% invalid - the
# crop lattice cell overran the source tile - so there is no marginal call
# anywhere in the population. Six of them are at 0.2%, 0.8%, 0.8%, 1.2%, 1.6%
# and 1.6% invalid, i.e. BELOW what check_missing_pixels tolerates, so this
# check is the only thing standing between them and shipping with a nodata
# strip; the narrowest is a 2-pixel column. Zero false positives: all 121
# crops with 100% valid coverage measured flat_edge_rows 0, so the branch most
# at risk of one - calm water or unbroken snow quantising to constant lines,
# declared in QC_GAPS - never fired on real imagery. The over-rejection the
# live run showed for us_naip (15/119) is a lattice/coverage problem, not a
# threshold one, and it is not fixable here.
MAX_EDGE_LINE_INVALID_FRACTION = 0.5
MAX_BORDER_RING_INVALID_FRACTION = 0.25
# A burned-in border is fully "valid" and so invisible to the mask; what gives
# it away is that it is CONSTANT. Measured per-line luma std over a full
# 1024-px line: synthetic fill 0.000; 0.5 DN sensor noise 0.381; 1.0 DN 0.686;
# 1.5 DN 1.007. 0.5 therefore separates "no variation at all" from "the
# calmest plausible real surface" with a 1.37x margin, where the plan's
# original 1.0 sat 0.7% away from 1.5 DN noise. Requiring 4 consecutive such
# lines from the very edge keeps one flat scanline of calm water from firing.
BORDER_FLAT_ROWS = 4
BORDER_FLAT_STD = 0.5

# Colour-infrared delivered as RGB. BOTH conditions must hold. Measured:
#   natural RGB          red excess  12 DN, r/g correlation  1.00  -> pass
#   terracotta / red soil            60 DN,                  1.00  -> pass
#   vegetated CIR                   117 DN,                 -0.01  -> fail
# The excess term alone cannot separate these (terracotta is over 40 DN); the
# correlation term is what saves the southern block's warm scenes, and what
# fires on CIR, where near-infrared is bright exactly where visible red is
# dark. Its limit is measured and declared in QC_GAPS.
FALSE_COLOUR_RED_EXCESS_DN = 40.0
FALSE_COLOUR_MAX_RG_CORR = 0.30

# Strong colour failure, three signatures. Measured populations:
#   per-band std      normal frame 37.5 DN, low-contrast frame 11.5 DN,
#                     dead channel exactly 0.0            -> MIN_BAND_STD 1.0
#   saturated fraction, worst band
#                     realistic bright snow 0.056, very bright snow 0.137,
#                     near-blown snow (250+-6 DN) 0.255   -> all pass;
#                     one clipped channel 0.398, wholly blown frame 0.371
#                     -> both fail. 2.6x margin to the realistic snow the
#                     parent spec asks us to keep; the near-blown cases sit
#                     close on purpose, because a frame that is a third pure
#                     white carries no content worth training on.
#   colour cast (largest band deviation from the grand mean, relative to it)
#                     natural 0.097, leaf-on green-dominant 0.244,
#                     terracotta 0.338 | broken red cast 0.539, CIR 0.678.
#                     These two populations do not have a clean gap, so the
#                     threshold is the geometric midpoint of the closest pair
#                     (sqrt(0.338 * 0.539) = 0.427), rounded to 0.45: 1.33x
#                     above the worst legitimate scene, 1.20x below the worst
#                     failure. The plan's original 0.35 was 3.5% away from
#                     terracotta - it would have thrown away real red-soil
#                     imagery. The overlap is declared in QC_GAPS.
MIN_BAND_STD = 1.0
MAX_BAND_SATURATED_FRACTION = 0.35
MAX_COLOUR_CAST = 0.45

# Same tolerance as probe.checks.check_georeferencing: one target pixel.
# UNCHANGED across two recalibrations against real crops. Measured on the 242
# real crops of the first COMPLETE live run, worst UNCOVERED GAP - ground the
# crop asked for that no contributing read delivered - per source:
#   es_pnoa / it_fvg / nl_pdok / si_dof            0.0000 m (the union of the
#                                                   reads covers the crop exactly)
#   swissimage_dop10 (ch_swisstopo, 4-8 tiles/crop) 0.0410 m
#   de_niedersachsen                               0.0970 m
#   us_naip                                        0.1000 m (0.6 m COG window
#                                                   snapped to whole pixels)
#   nz_linz                                        0.1021 m  <- worst in the pool
# 1.0 m therefore sits ~10x above the worst real gap, and every one of those
# gaps is under half a native pixel of its own source. A mosaic displaced far
# enough to uncover the crop still fails by the full displacement.
#
# The margin is a MEASURED one, not an assumed one. Of the 242 crops, 218 had
# a gap of exactly 0.0000 m, 24 had one at all, the largest 15 of those lay
# between 0.0233 and 0.1021 m, and NOT ONE lay anywhere between 0.1021 m and
# the tolerance. Nothing in the real population is a marginal call here.
ORTHO_TOL_M = 1.0

# Product geometries that parent §9's "oblique imagery" rejection admits.
# Anything else - including an absent or unknown value - is refused, because
# obliqueness is not recoverable from a single crop's pixels and guessing
# would admit exactly the imagery the parent spec excludes.
ORTHO_GEOMETRIES = ("ortho", "true_ortho", "rendered_mosaic")


def luma(rgb: np.ndarray) -> np.ndarray:
    a = rgb.astype(np.float64)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


def _unevaluable(name: str) -> CheckResult:
    """A crop with no valid pixels is already rejected by `missing_pixels`, so
    the checks that read only valid pixels report honestly that they could not
    be evaluated rather than inventing a verdict or raising. "skip" is not a
    reason, so it cannot silently become a rejection cause - and it cannot
    silently become a pass either."""
    return CheckResult(name, "skip", "no valid pixels to measure")


def check_missing_pixels(valid: np.ndarray) -> CheckResult:
    frac = float(1.0 - valid.mean())
    metrics = {"invalid_fraction": frac}
    if frac > MAX_INVALID_FRACTION:
        return CheckResult("missing_pixels", "fail",
                           f"invalid fraction {frac:.4f} exceeds "
                           f"{MAX_INVALID_FRACTION}", metrics)
    return CheckResult("missing_pixels", "pass", metrics=metrics)


def _flat_edge_rows(lum: np.ndarray) -> int:
    """Longest run of constant lines starting at any frame edge. A burned-in
    border is fully 'valid' and therefore invisible to the mask."""
    best = 0
    for arr in (lum, lum[::-1], lum.T, lum.T[::-1]):
        run = 0
        for i in range(min(BORDER_RING_PX * 4, arr.shape[0])):
            if float(arr[i].std()) < BORDER_FLAT_STD:
                run += 1
            else:
                break
        best = max(best, run)
    return best


def check_source_border(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    ring = np.zeros(valid.shape, bool)
    ring[:BORDER_RING_PX, :] = True
    ring[-BORDER_RING_PX:, :] = True
    ring[:, :BORDER_RING_PX] = True
    ring[:, -BORDER_RING_PX:] = True
    ring_invalid = float(1.0 - valid[ring].mean())
    edge_line = max(float(1.0 - line.mean()) for line in
                    (valid[0, :], valid[-1, :], valid[:, 0], valid[:, -1]))
    flat_rows = _flat_edge_rows(luma(rgb))
    metrics = {"ring_invalid_fraction": ring_invalid, "flat_edge_rows": flat_rows,
               "edge_line_invalid_fraction": edge_line}
    if edge_line > MAX_EDGE_LINE_INVALID_FRACTION:
        return CheckResult("source_border", "fail",
                           f"{edge_line:.3f} of an outermost frame line is invalid",
                           metrics)
    if ring_invalid > MAX_BORDER_RING_INVALID_FRACTION:
        return CheckResult("source_border", "fail",
                           f"{ring_invalid:.3f} of the frame edge is invalid", metrics)
    if flat_rows >= BORDER_FLAT_ROWS:
        return CheckResult("source_border", "fail",
                           f"{flat_rows} constant lines at the frame edge look like a "
                           f"burned-in border", metrics)
    return CheckResult("source_border", "pass", metrics=metrics)


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a = a.astype(np.float64).ravel()
    b = b.astype(np.float64).ravel()
    if a.std() < 1e-9 or b.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def check_false_colour(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    """Colour-infrared delivered as if it were RGB: near-infrared lands in the
    red channel, so red dominates AND decorrelates from green (in natural
    colour the two track each other closely)."""
    if not valid.any():
        return _unevaluable("false_colour")
    px = rgb[valid]
    means = [float(px[:, i].mean()) for i in range(3)]
    excess = means[0] - max(means[1], means[2])
    corr_rg = _corr(rgb[..., 0][valid], rgb[..., 1][valid])
    metrics = {"band_means": means, "red_excess_dn": excess, "corr_rg": corr_rg}
    if excess > FALSE_COLOUR_RED_EXCESS_DN and corr_rg < FALSE_COLOUR_MAX_RG_CORR:
        return CheckResult("false_colour", "fail",
                           f"red exceeds green/blue by {excess:.1f} DN with "
                           f"red-green correlation {corr_rg:.3f}", metrics)
    return CheckResult("false_colour", "pass", metrics=metrics)


def check_colour_failure(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    if not valid.any():
        return _unevaluable("colour_failure")
    px = rgb[valid].astype(np.float64)
    stds = [float(px[:, i].std()) for i in range(3)]
    sats = [float(np.mean(px[:, i] >= 254)) for i in range(3)]
    means = [float(px[:, i].mean()) for i in range(3)]
    grand = float(np.mean(means))
    cast = max(abs(m - grand) for m in means) / grand if grand > 0 else 0.0
    metrics = {"band_std": stds, "band_saturated_fraction": sats,
               "band_means": means, "colour_cast": cast}
    flat = [i for i, s in enumerate(stds) if s < MIN_BAND_STD]
    if flat:
        return CheckResult("colour_failure", "fail",
                           f"constant band(s) at index {flat}", metrics)
    clipped = [i for i, s in enumerate(sats) if s > MAX_BAND_SATURATED_FRACTION]
    if clipped:
        return CheckResult("colour_failure", "fail",
                           f"saturated band(s) at index {clipped}", metrics)
    if cast > MAX_COLOUR_CAST:
        return CheckResult("colour_failure", "fail",
                           f"global colour cast {cast:.3f} exceeds {MAX_COLOUR_CAST}",
                           metrics)
    return CheckResult("colour_failure", "pass", metrics=metrics)


def check_oblique(geometry: str) -> CheckResult:
    """Parent §9 rejects oblique imagery. Obliqueness is a product property
    the registry already states (`geometry`), and it is not recoverable from a
    single crop's pixels - so it is checked where it is actually known."""
    if geometry in ORTHO_GEOMETRIES:
        return CheckResult("oblique_imagery", "pass", metrics={"geometry": geometry})
    return CheckResult("oblique_imagery", "fail",
                       f"product geometry {geometry!r} is not orthorectified",
                       {"geometry": geometry})


def delivered_bbox(provenance: Provenance) -> tuple[float, float, float, float]:
    """The ground one native read actually delivered. Transform and window are
    both NATIVE, so a 0.5 m source reading a 2048 px window lands on the same
    1024 m of ground as a 1.0 m source reading 1024 px.

    The corners are SORTED, not named positionally. `f` is the northern edge
    only when `e` is negative; on a south-up raster (row 0 at the southern
    edge, as AT BEV's national DOP BigTIFFs are stored) it is the southern
    edge, and naming them positionally inverts the box. An inverted box makes
    `uncovered_gap_m` report a hole exactly the height of the crop, failing a
    geometrically correct read. This is the same assumption
    `rasterio.windows.from_bounds` makes, and the reason
    `drivers/raster/affine_window` and `probe/checks` both sort here too.
    """
    a, _, c, _, e, f = provenance.transform
    _, _, w, h = provenance.native_window
    xmin, xmax = sorted((c, c + a * w))
    ymin, ymax = sorted((f, f + e * h))
    return (xmin, ymin, xmax, ymax)


def uncovered_gap_m(bbox: tuple[float, float, float, float],
                    delivered: Sequence[tuple[float, float, float, float]]) -> float:
    """How deep the deepest hole in the crop's ground is, in metres: the side
    of the largest square that fits inside the ground the crop asked for and
    the UNION of the reads did not deliver.

    Formally the maximum over all axis-aligned rectangles lying wholly in the
    uncovered region of that rectangle's SHORTER side. That is the statistic a
    1.0 m tolerance can be stated against, and it is the only one of the
    obvious candidates that is neither loose nor trigger-happy:

      * an AREA cannot be compared with a length - a 1024 m x 0.02 m sliver
        left by pixel snapping is 20 m2 and harmless, a 5 m x 5 m hole is
        25 m2 and is not;
      * measuring the extent of the whole uncovered REGION rejects that same
        sliver, because four reads each snapping 0.05 m short of their shared
        internal edges leave a cross that spans the crop end to end. Both the
        us_naip L (0.10 m) and the ch_swisstopo cross (0.04 m) are exactly
        this shape in the real data;
      * measuring one cut-up piece of it under-reports, because a neighbouring
        read's edge can split a hole at an arbitrary line.

    The largest inscribed rectangle has none of those failures: the 0.05 m
    cross measures 0.05 m, a mosaic displaced 12 m measures 12 m, and a
    missing tile measures the whole of the ground it owed.

    Union, not the outer hull: four reads meeting at the crop's centre and
    each falling 8 m short of it have a hull that contains the crop exactly
    and a 16 m hole in the middle.
    """
    ex0, ey0, ex1, ey1 = bbox
    if ex1 <= ex0 or ey1 <= ey0:
        return 0.0
    # Cut the crop on the grid of every read edge that falls inside it: within
    # one cell the cover is constant, so the exact geometry survives.
    xs = sorted({ex0, ex1} | {min(max(v, ex0), ex1)
                              for b in delivered for v in (b[0], b[2])})
    ys = sorted({ey0, ey1} | {min(max(v, ey0), ey1)
                              for b in delivered for v in (b[1], b[3])})
    nx, ny = len(xs) - 1, len(ys) - 1
    open_cell = [[False] * ny for _ in range(nx)]
    for i in range(nx):
        cx = 0.5 * (xs[i] + xs[i + 1])
        for j in range(ny):
            cy = 0.5 * (ys[j] + ys[j + 1])
            open_cell[i][j] = not any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3]
                                      for b in delivered)
    worst = 0.0
    # Every band of consecutive rows, then the longest runs of columns
    # uncovered right through it. The grid is bounded by the tiles per crop,
    # so this is a few thousand operations at most.
    for j0 in range(ny):
        band = list(open_cell[i][j0] for i in range(nx))
        for j1 in range(j0, ny):
            if j1 > j0:
                band = [band[i] and open_cell[i][j1] for i in range(nx)]
            if not any(band):
                break
            height = ys[j1 + 1] - ys[j0]
            if height <= worst:
                continue
            i = 0
            while i < nx:
                if not band[i]:
                    i += 1
                    continue
                start = i
                while i < nx and band[i]:
                    i += 1
                worst = max(worst, min(xs[i] - xs[start], height))
    return worst


def check_orthorectification(provenances: Provenance | Sequence[Provenance],
                             bbox: tuple[float, float, float, float], *,
                             tol_m: float = ORTHO_TOL_M) -> CheckResult:
    """Ground the crop asked for that the source did not deliver.

    The statistic is the SHORTFALL - ground the crop will never have - not the
    corner displacement. A route that cannot read an arbitrary native window
    delivers a superset and the crop is cut from it by ground coordinates:
    WMTS fetches whole tiles, a COG window snaps to whole native pixels.
    Excess is tile-grid padding and costs the crop nothing. Corner
    displacement conflates the two and, measured on the first live run,
    rejected all 16 nl_pdok crops for 34-106 m of padding around ground that
    was delivered in full.

    The shortfall is measured over EVERY contributing read, not the primary
    one. A crop assembled from several source tiles gets one read per tile,
    and `fetch._read_crop` clips each to the ground ITS OWN TILE declares -
    so the primary read is SUPPOSED to be short by whatever the others owe.
    Measured on the first complete live run, reading the primary alone
    rejected 48 of 242 crops, every one of them a mosaic and no single-tile
    crop at all: all 14 ch_swisstopo (whose 1 km tiles mean every crop is a
    mosaic), 15/51 si_dof, 9/23 de_niedersachsen, 5/12 nz_linz, 5/94 us_naip.
    Their unions covered the requested ground with 0.10 m to spare at worst,
    and 34 of the 48 were 100% valid pixels.
    """
    if isinstance(provenances, Provenance):
        provenances = (provenances,)
    reads = tuple(provenances)
    if not reads:
        raise ValueError("check_orthorectification needs at least one read; a "
                         "crop with no provenance cannot be re-fetched at all")
    delivered = [delivered_bbox(p) for p in reads]
    gap = uncovered_gap_m(bbox, delivered)

    # Reported, never the verdict: the PRIMARY read's own signed shortfall,
    # negative when it delivered more ground than the crop asked for. It is
    # the number the live run rejected on, kept so the padding and the
    # per-read geometry stay auditable.
    px0, py0, px1, py1 = delivered[0]
    ex0, ey0, ex1, ey1 = bbox
    shortfall = max(px0 - ex0, py0 - ey0, ex1 - px1, ey1 - py1)
    delta = max(abs(g - r) for g, r in zip(delivered[0], bbox))
    metrics = {"max_corner_delta_m": delta, "ground_shortfall_m": shortfall,
               "uncovered_gap_m": gap, "source_reads": len(reads),
               "got_bbox": list(delivered[0]), "expected_bbox": list(bbox)}
    if gap > tol_m:
        return CheckResult("orthorectification_error", "fail",
                           f"{len(reads)} read(s) left {gap:.3f} m of the ground "
                           f"the crop asked for uncovered, exceeding {tol_m} m",
                           metrics)
    return CheckResult("orthorectification_error", "pass", metrics=metrics)


# ── pixel-artefact checks ─────────────────────────────────────────────────────
MAX_CLOUD_FRACTION = 0.05
CLOUD_MIN_CHANNEL_DN = 200.0
CLOUD_MAX_SATURATION = 0.15
# Cloud is bright, neutral AND textureless. The texture term is what keeps
# snow - which parent §8 permits, labelled - out of the cloud count. Measured:
# median local std tracks the surface's own variation 1:1 (1 DN -> 1.03,
# 4 DN -> 3.96, 10 DN -> 9.89), so 6.0 says "less than 6 DN of variation
# anywhere in a 9x9 window". Cloud measures 0.00; textured snow at 10 DN
# measures 9.89, a 1.65x margin. Anything genuinely featureless and near-white
# - an unbroken snowfield, a large white roof, fresh concrete - is counted as
# cloud. That is a deliberate over-rejection with a measured boundary, and it
# is declared in QC_GAPS rather than hidden behind a permissive threshold.
MAX_CLOUD_LOCAL_STD = 6.0
CLOUD_TEXTURE_WINDOW_PX = 9

# "Shadow" here means "too dark to carry detail", and deliberately does not
# distinguish cast shadow from low illumination: for a training crop they mean
# the same thing. Measured fraction below 35 DN: clear frame 0.000, dim alpine
# valley 0.092, a uniformly very dark frame 0.296 | a frame with a hard shadow
# over 47% of it 0.469. The two populations are adjacent (1.18x below, 1.34x
# above) because darkness is a continuum, not two classes.
SHADOW_LUMA_DN = 35.0
MAX_SHADOW_FRACTION = 0.35

# Haze lifts the black point and crushes contrast while leaving luma in the
# mid range. All three must hold, so a bright snowfield (high black point,
# low contrast, but very high median luma) is not mislabelled. Measured
# (black point / contrast / median luma):
#   clear                 40 / 106 / 105   pass
#   thin haze             69 /  90 / 123   pass (black point below threshold)
#   flat overcast light   94 /  64 / 132   pass (contrast above threshold)
#   heavy haze           146 /  42 / 172   FAIL
#   snow                 198 /  33 / 215   pass (snow guard)
# MIN_CONTRAST_DN is 50, not the plan's 60: at 60 the flat-overcast frame sat
# 6% away from being called haze, and flat light is legitimate imagery - much
# of the target leaf-off style is shot in it. 50 is the geometric midpoint of
# 42 and 64, leaving 1.19x / 1.28x.
MAX_BLACK_POINT_DN = 70.0
MIN_CONTRAST_DN = 50.0
SNOW_MEDIAN_LUMA_DN = 190.0

SEAM_MEDIAN_STEP_DN = 8.0
SEAM_CONSISTENCY = 0.90
SEAM_EDGE_MARGIN_PX = 2
# The per-pixel step and its sign consistency are not enough on their own: a
# bright linear feature (a road, a canal) running parallel to the frame
# produces exactly that signature at each of its two edges, and measured, the
# plan's pixel-only test flags every one of them. What a narrow feature cannot
# do is move the MEDIAN TONE OF A WHOLE HALF-FRAME, because it is a small
# fraction of the samples; a real seam moves it by the full step. Measured at
# the 1024 px production size, half-frame median shift:
#   seam +25 DN                        20.0  -> detected
#   seam +25 DN at 1/8 frame width     23.0  -> detected
#   seam +10 DN                         6.0  -> MISSED (sensitivity floor)
#   bright road 4 / 12 / 30 / 60 px      <8  -> all four correctly ignored
#   dark canal 4 / 30 px                 <8  -> both correctly ignored
# The ~5 DN gap between a 25 DN seam and its measured 20 DN is the residual
# tonal asymmetry between two halves of real content; it is the noise floor of
# this statistic and it sets the ~20 DN detection floor declared in QC_GAPS.
#
# MEASURED ON REAL IMAGERY (162 crops, first live run, 2026-07-30): with
# invalid pixels excluded, the seam count is 0 on all 162 - including all 74
# us_naip crops (64 of them at 100% valid coverage), whose section-line field
# boundaries were suspected of reading as seams. They do not; that suspicion
# is refuted. Before the mask was
# honoured the check fired on 11 crops, every one of them at an imagery/nodata
# boundary, and every one of them already rejected by missing_pixels or
# source_border. Real orthophoto mosaics are tone-balanced, so this check has
# no measured positives on real data either; its calibration therefore still
# rests on the synthetic seams above, and the pool cannot yet say what a real
# seam scores.
SEAM_MIN_SIDE_PX = 32

# Blockiness is a continuum in JPEG quality, not two populations, so this is a
# policy point rather than a class boundary. Measured on the same frame:
#   q95 1.16  q90 1.47  q75 1.79  q60 2.27 | q50 2.47  q45 2.65  q40 2.98
#   q30 3.56  q20 4.67  q8 13.73
# 2.5 is the geometric midpoint of "clearly fine" (q75) and "clearly severe"
# (q30): it admits q>=60 and rejects q<=45. The plan's 1.6 would have rejected
# every source delivering better than about q85, which is most orthophoto
# delivery, and would have emptied the pilot pool.
MAX_BLOCKINESS = 2.5
JPEG_BLOCK_PX = 8

# Unsharp ringing: REPORTED, NEVER REJECTED. There is no MAX_HALO_RATIO any
# more, because the statistic does not have two populations to put a threshold
# between. Measured on 162 real crops (first live run, 2026-07-30):
#   min 0.025 | p5 0.304 | median 0.540 | p95 0.639 | max 0.661
#   per source, worst: es_pnoa 0.661, us_naip 0.658, si_dof 0.650,
#                      de_niedersachsen 0.632, nl_pdok 0.594, nz_linz 0.500
#   correlation with mean_gradient +0.665
# and the control that decides it - unsharp-masking the same real crops:
#   featureless NAIP  0.025 -> x1.0 0.044 -> x2.5 0.070
#   Dutch suburb      0.173 -> x1.0 0.329 -> x2.5 0.502
#   Spanish town      0.661 -> x1.0 0.779 -> x2.5 0.842
# A full unsharp mask moves the number by at most +0.158; scene content moves
# it by 0.636. So an obviously ringing crop can score an order of magnitude
# BELOW an untouched one, and any threshold sorts by how built-up the scene is
# - which is the opposite of what this corpus wants. The old 0.45 rejected
# 83% of real orthophoto imagery on exactly that basis.
#
# Retiring the threshold does not retire the number: halo_ratio and
# mean_gradient are still measured and still recorded on every crop, so the
# evidence to revisit this is being collected. The gap is declared in QC_GAPS.
HALO_OVERSHOOT_DN = 20.0
HALO_EDGE_QUANTILE = 0.99
HALO_MEDIAN_SIZE = 9

# quality_score references, not thresholds: the value of each metric at which
# its term is fully earned (detail) or fully spent (black point).
DETAIL_REFERENCE_GRADIENT = 24.0
BLACK_POINT_REFERENCE_DN = 140.0


def _local_std(lum: np.ndarray, size: int = CLOUD_TEXTURE_WINDOW_PX) -> np.ndarray:
    mean = uniform_filter(lum, size=size)
    mean_sq = uniform_filter(lum * lum, size=size)
    return np.sqrt(np.clip(mean_sq - mean * mean, 0.0, None))


def check_cloud(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    if not valid.any():
        return _unevaluable("cloud")
    a = rgb.astype(np.float64)
    mx, mn = a.max(axis=2), a.min(axis=2)
    saturation = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1.0), 0.0)
    texture = _local_std(luma(rgb))
    cloudy = ((mn > CLOUD_MIN_CHANNEL_DN) & (saturation < CLOUD_MAX_SATURATION)
              & (texture < MAX_CLOUD_LOCAL_STD))
    frac = float(cloudy[valid].mean())
    metrics = {"cloud_fraction": frac}
    if frac > MAX_CLOUD_FRACTION:
        return CheckResult("cloud", "fail",
                           f"cloud fraction {frac:.4f} exceeds {MAX_CLOUD_FRACTION}",
                           metrics)
    return CheckResult("cloud", "pass", metrics=metrics)


def check_shadow(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    if not valid.any():
        return _unevaluable("shadow")
    lum = luma(rgb)
    frac = float((lum[valid] < SHADOW_LUMA_DN).mean())
    metrics = {"shadow_fraction": frac}
    if frac > MAX_SHADOW_FRACTION:
        return CheckResult("shadow", "fail",
                           f"deep-shadow fraction {frac:.4f} exceeds "
                           f"{MAX_SHADOW_FRACTION}", metrics)
    return CheckResult("shadow", "pass", metrics=metrics)


def check_haze(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    if not valid.any():
        return _unevaluable("haze")
    lum = luma(rgb)
    mn = rgb.astype(np.float64).min(axis=2)
    black_point = float(np.percentile(mn[valid], 2.0))
    contrast = float(np.percentile(lum[valid], 98.0) - np.percentile(lum[valid], 2.0))
    median_luma = float(np.median(lum[valid]))
    metrics = {"black_point_dn": black_point, "contrast_dn": contrast,
               "median_luma_dn": median_luma}
    if (black_point > MAX_BLACK_POINT_DN and contrast < MIN_CONTRAST_DN
            and median_luma < SNOW_MEDIAN_LUMA_DN):
        return CheckResult("haze", "fail",
                           f"black point {black_point:.1f} DN with contrast "
                           f"{contrast:.1f} DN at median luma {median_luma:.1f} DN",
                           metrics)
    return CheckResult("haze", "pass", metrics=metrics)


def _half_step(lum: np.ndarray, axis: int, index: int) -> float:
    """Shift in median tone between everything on one side of a boundary and
    everything on the other. Robust to any feature that is a small fraction of
    a half-frame, which is what separates a seam from a linear ground feature
    running parallel to the frame. Returns 0 for a boundary too close to the
    edge to have two sides worth comparing - edge artefacts are
    `check_source_border`'s business - and for a side with no valid pixels
    left to take a median over."""
    lo = np.take(lum, range(0, index + 1), axis=axis)
    hi = np.take(lum, range(index + 1, lum.shape[axis]), axis=axis)
    if lo.shape[axis] < SEAM_MIN_SIDE_PX or hi.shape[axis] < SEAM_MIN_SIDE_PX:
        return 0.0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # all-NaN side
        a, b = float(np.nanmedian(hi)), float(np.nanmedian(lo))
    if not (np.isfinite(a) and np.isfinite(b)):
        return 0.0
    return a - b


def _seam_count(lum: np.ndarray, valid: np.ndarray, axis: int) -> int:
    """Boundaries where the tonal step is large, consistent along the whole
    frame, AND survives as a shift in the median tone of the two half-frames
    either side. A natural feature rarely runs the full 1024 px with one sign,
    and a narrow one cannot move a half-frame median.

    Invalid pixels are excluded, not read as tone. A nodata fill is a
    perfectly axis-aligned, perfectly sign-consistent, ~100 DN step against
    real content, so a crop whose lattice cell overran the source tile
    otherwise reads as a textbook seam - which is what happened to all 11
    real crops this check rejected on the first live run."""
    lm = np.where(valid, lum, np.nan)
    d = np.diff(lm, axis=axis)
    other = 1 - axis
    finite = np.isfinite(d)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # all-NaN line
        med = np.nanmedian(d, axis=other)
    n = finite.sum(axis=other)
    agree = (np.sign(d) == np.expand_dims(np.sign(med), axis=other)) & finite
    consistency = np.where(n > 0, agree.sum(axis=other) / np.maximum(n, 1), 0.0)
    hit = (np.isfinite(med) & (np.abs(np.nan_to_num(med)) >= SEAM_MEDIAN_STEP_DN)
           & (consistency >= SEAM_CONSISTENCY))
    hit[:SEAM_EDGE_MARGIN_PX] = False
    hit[-SEAM_EDGE_MARGIN_PX:] = False
    return int(sum(1 for i in np.flatnonzero(hit)
                   if abs(_half_step(lm, axis, int(i))) >= SEAM_MEDIAN_STEP_DN))


def check_mosaic_seam(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    lum = luma(rgb)
    count = _seam_count(lum, valid, axis=1) + _seam_count(lum, valid, axis=0)
    metrics = {"seam_count": count}
    if count > 0:
        return CheckResult("mosaic_seam", "fail",
                           f"{count} full-frame tonal discontinuit(ies)", metrics)
    return CheckResult("mosaic_seam", "pass", metrics=metrics)


def check_severe_compression(rgb: np.ndarray, valid: np.ndarray) -> CheckResult:
    """JPEG blocking: absolute differences concentrated on the 8-pixel grid."""
    lum = luma(rgb)
    ratios = []
    for axis in (0, 1):
        d = np.abs(np.diff(lum, axis=axis))
        idx = np.arange(1, lum.shape[axis])
        on_grid = (idx % JPEG_BLOCK_PX) == 0
        if not on_grid.any() or on_grid.all():
            continue
        take = (lambda m: d[m, :]) if axis == 0 else (lambda m: d[:, m])
        grid_mean = float(take(on_grid).mean())
        other_mean = float(take(~on_grid).mean())
        ratios.append(grid_mean / max(other_mean, 1e-6))
    blockiness = max(ratios) if ratios else 1.0
    metrics = {"blockiness": blockiness}
    if blockiness > MAX_BLOCKINESS:
        return CheckResult("severe_compression", "fail",
                           f"8-pixel-grid blockiness {blockiness:.3f} exceeds "
                           f"{MAX_BLOCKINESS}", metrics)
    return CheckResult("severe_compression", "pass", metrics=metrics)


def measure_sharpening_halo(rgb: np.ndarray, valid: np.ndarray) -> dict:
    """Fraction of the strongest-gradient pixels whose value a local median
    rejects, plus the mean gradient. A MEASUREMENT, not a check: it is
    reported on every crop and no crop is refused on it. See the constant
    block above and the QC_GAPS entry for the 162-crop measurement that
    retired the threshold. `mean_gradient` is also the detail term of
    `quality_score`, which is the one thing this statistic is genuinely good
    for."""
    lum = luma(rgb)
    gx, gy = sobel(lum, axis=1), sobel(lum, axis=0)
    magnitude = np.hypot(gx, gy)
    threshold = float(np.quantile(magnitude, HALO_EDGE_QUANTILE))
    edge = magnitude >= threshold
    base = median_filter(lum, size=HALO_MEDIAN_SIZE)
    excess = np.abs(lum - base)
    ratio = float((excess[edge] > HALO_OVERSHOOT_DN).mean()) if edge.any() else 0.0
    return {"halo_ratio": ratio, "mean_gradient": float(magnitude.mean())}


# ── the suite ─────────────────────────────────────────────────────────────────
def _clamp01(v: float) -> float:
    return float(min(1.0, max(0.0, v)))


def quality_score(metrics: dict, valid_fraction: float) -> float:
    """Higher is better. The allocator orders its greedy fill by this, so it
    decides which of two admissible crops ships - never whether a crop is
    admissible, which is `run_qc`'s job alone.

    Every term is a bounded quantity already measured by a check, so a score
    is reproducible from the stored metrics without re-reading pixels, and a
    ranking can be recomputed and audited after the fact.

    The weights sum to 1.0 and split 0.65 "how much usable content is here"
    against 0.35 "how clean is it":

      0.30 valid coverage      A crop that is 60% real ground teaches less than
                               one that is 100% real ground, and the missing
                               part is not recoverable by any later stage. It
                               is the largest single term because it bounds
                               every other one - artefact metrics measured over
                               a mostly-invalid crop are measured over less.
      0.35 detail              Mean gradient magnitude against
                               DETAIL_REFERENCE_GRADIENT. This is the term that
                               separates a flat field from a town at equal
                               cleanliness, and the corpus exists to teach
                               structure. Saturating rather than unbounded, so
                               a noisy crop cannot buy rank with noise. It
                               carries the 0.10 that used to sit on the
                               sharpening-halo term: halo_ratio was measured to
                               correlate +0.665 with mean_gradient on real
                               crops, so `1 - halo` was an INVERTED detail
                               term, ranking woodland above town centres. Its
                               weight belongs with the term that measures the
                               same thing with the right sign.
      0.15 cloud              Residual cloud below the rejection threshold is
                               the artefact that most changes what the model
                               sees, so it leads the artefact terms.
      0.10 haze/black point    Recoverable in principle by conditioning
                               (parent §5), hence half the cloud weight.
      0.10 compression         Ditto: degrades detail but does not invent it.

    Each artefact term is normalised by its own rejection threshold, so 0
    means "at the limit of what QC admits" and 1 means "none of it". The
    ordering, not the absolute value, is what the allocator consumes.
    """
    detail = _clamp01(metrics.get("mean_gradient", 0.0) / DETAIL_REFERENCE_GRADIENT)
    cloud = _clamp01(metrics.get("cloud_fraction", 0.0) / MAX_CLOUD_FRACTION)
    haze = _clamp01(metrics.get("black_point_dn", 0.0) / BLACK_POINT_REFERENCE_DN)
    block = _clamp01((metrics.get("blockiness", 1.0) - 1.0) / (MAX_BLOCKINESS - 1.0))
    return _clamp01(0.30 * _clamp01(valid_fraction)
                    + 0.35 * detail
                    + 0.15 * (1.0 - cloud)
                    + 0.10 * (1.0 - haze)
                    + 0.10 * (1.0 - block))


@dataclass(frozen=True)
class QcResult:
    status: str                       # "pass" | "reject"
    reasons: tuple[str, ...]
    score: float
    checks: tuple[CheckResult, ...]
    metrics: dict


def run_qc(rgb: np.ndarray, valid: np.ndarray, *, geometry: str,
           provenance: Provenance, bbox: tuple[float, float, float, float],
           provenances: Sequence[Provenance] | None = None) -> QcResult:
    """Every parent §9 check, every time. No short-circuit: a report that
    stops at the first failure cannot say why a crop was bad.

    `provenances` is EVERY read the crop was assembled from, primary first;
    `provenance` alone is the primary, which is all the shipped candidate
    table carries. Only `check_orthorectification` needs the full set, and it
    needs it: a crop mosaicked from four tiles has four reads that each cover
    only their own tile's share of it, so measuring the primary alone reads
    the other tiles' share as missing ground. A caller that passes only the
    primary gets the primary measured, which is correct for the 108 of 242
    real crops that come from one tile.

    `measure_sharpening_halo` is run alongside but is not a check: it is a
    reported statistic with no verdict attached (QC_GAPS says why), and its
    metrics are merged into the record like any other."""
    reads = tuple(provenances) if provenances else (provenance,)
    checks = (
        check_missing_pixels(valid),
        check_source_border(rgb, valid),
        check_cloud(rgb, valid),
        check_shadow(rgb, valid),
        check_haze(rgb, valid),
        check_mosaic_seam(rgb, valid),
        check_severe_compression(rgb, valid),
        check_false_colour(rgb, valid),
        check_colour_failure(rgb, valid),
        check_oblique(geometry),
        check_orthorectification(reads, bbox),
    )
    metrics: dict = dict(measure_sharpening_halo(rgb, valid))
    for c in checks:
        metrics.update(c.metrics)
    reasons = tuple(c.name for c in checks if c.status == "fail")
    status = "reject" if reasons else "pass"
    score = 0.0 if reasons else quality_score(metrics, float(valid.mean()))
    return QcResult(status=status, reasons=reasons, score=score,
                    checks=checks, metrics=metrics)
