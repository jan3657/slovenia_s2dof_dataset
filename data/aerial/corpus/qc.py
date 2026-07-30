"""Per-crop quality rejection (parent §9), one named check per reason.

Each check returns a `probe.checks.CheckResult` whose NAME IS THE REASON
STRING, so the reason list is `tuple(c.name for c in checks if c.status ==
"fail")` and a rejection can never be counted without being explained (design
§5 invariant 5).

Thresholds are deliberately conservative, in the same spirit as
`probe.checks.MAX_SATURATED_FRACTION`: legitimate high-contrast aerial imagery
- snow, deep alpine shadow, a bright quarry - must not be thrown away, so a
check fires only on the signature of a genuine defect. Every constant below
carries the two measured populations it separates and the margin between
them; `data/aerial/tests/test_corpus_qc.py` constructs both populations, so
moving a constant breaks a test rather than silently changing the corpus.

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
  * ORTHORECTIFICATION, fully. `check_orthorectification` measures
    georeferencing displacement, which is the auditable part. Building lean
    and seam smear need a reference image and are not detected.

Coverage is checked far more tightly here than `grid.resample`'s
`MIN_VALID_FRACTION` (0.5) floor: that floor is what stops a resample from
padding, whereas parent §9 rejects missing pixels outright. The relation
between the two is asserted by test, not left to comment.
"""
from __future__ import annotations

import numpy as np

from data.aerial.probe.checks import CheckResult
from data.aerial.types import Provenance

QC_REASONS = (
    "missing_pixels", "source_border", "cloud", "shadow", "haze", "mosaic_seam",
    "severe_compression", "sharpening_halo", "false_colour", "colour_failure",
    "oblique_imagery", "orthorectification_error",
)

QC_GAPS = (
    "watermarks / labels / overlays (parent §9): no reliable detector after three "
    "failed attempts; unresolved. It is a route-and-level property measured by "
    "data/aerial/probe/watermark.py, not a per-crop one, so no check lives here. "
    "Wave A uses only unrendered native routes, where the failure mode does not "
    "arise. No QC check depends on it.",
    "orthorectification errors (parent §9): only georeferencing displacement is "
    "measured. Building lean and mosaic smear require a reference image and are "
    "not detected.",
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
ORTHO_TOL_M = 1.0

# Product geometries that parent §9's "oblique imagery" rejection admits.
# Anything else - including an absent or unknown value - is refused, because
# obliqueness is not recoverable from a single crop's pixels and guessing
# would admit exactly the imagery the parent spec excludes.
ORTHO_GEOMETRIES = ("ortho", "true_ortho", "rendered_mosaic")


def luma(rgb: np.ndarray) -> np.ndarray:
    a = rgb.astype(np.float64)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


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


def check_orthorectification(provenance: Provenance,
                             bbox: tuple[float, float, float, float], *,
                             tol_m: float = ORTHO_TOL_M) -> CheckResult:
    """Displacement between the ground the crop asked for and the ground the
    source actually delivered. Same arithmetic as
    `probe.checks.check_georeferencing`, applied per crop: the transform and
    the window are both NATIVE, so a 0.5 m source reading a 2048 px window
    lands on the same 1024 m of ground as a 1.0 m source reading 1024 px."""
    a, _, c, _, e, f = provenance.transform
    _, _, w, h = provenance.native_window
    got = (c, f + e * h, c + a * w, f)
    delta = max(abs(g - r) for g, r in zip(got, bbox))
    metrics = {"max_corner_delta_m": delta, "got_bbox": list(got),
               "expected_bbox": list(bbox)}
    if delta > tol_m:
        return CheckResult("orthorectification_error", "fail",
                           f"corner displacement {delta:.3f} m exceeds {tol_m} m",
                           metrics)
    return CheckResult("orthorectification_error", "pass", metrics=metrics)
