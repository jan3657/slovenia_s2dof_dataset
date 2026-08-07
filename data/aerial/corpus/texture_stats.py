"""HR-derived texture statistics for one 1024x1024 RGB crop (roadmap §5.3).

Four pure-numpy statistics, each a float plus a binned, phrase-ready
category. These are measured on the HIGH-RESOLUTION pixels themselves, which
is legitimate for Decision A (the caption describes the training image) and
must be flagged for any Decision-B reuse - hence every result carries the
provenance string `hr_texture_v1` and `ccr_v2` stores it under a slot named
`hr_texture`, never mixed into the WorldCover-derived slots.

The four measurements:

  * `edge_density` - mean Sobel gradient magnitude of the grey image.
    Separates smooth open land from finely structured scenes.
  * `orientation_coherence` - magnitude-weighted resultant of the gradient
    angle folded MODULO 90 degrees (`|sum w * exp(4i*theta)| / sum w`). A
    rectilinear street grid has edges in two perpendicular directions; the
    mod-90 fold maps both onto one angle, so a grid measures high whatever
    its bearing while organic layouts cancel. The mod-90 fold alone cannot
    tell a two-axis grid from a single dominant orientation (stripes, a
    ploughing direction), so the mod-180 resultant
    (`|sum w * exp(2i*theta)| / sum w`) ships alongside it: perpendicular
    axes cancel under mod-180 while one axis survives. `regular_grid` is
    only claimed when mod-90 is high AND mod-180 is low (a true two-axis
    grid); high on both is the `aligned` category - strongly aligned linear
    features, no grid claim. Only phrased when there is enough edge signal
    to carry an orientation at all.
  * `greenness` - mean chromatic excess-green index (2g - r - b on
    chromaticity coordinates, i.e. 3G/(R+G+B) - 1). Only phrased when the
    cover vector says vegetation is actually present, so a green-painted
    roof never earns a vegetation phrase on its own.
  * `shadow_fraction` - fraction of pixels darker than a luma floor. Only
    phrased above `SHADOW_PHRASE_T` ("long shadows"); small values are noise
    from water and roof faces, not sun geometry.

Thresholds were set against a 24-crop pilot sample drawn across all four
blocks (2026-08-07): edge densities spanned 0.04-0.45 with an inter-block
spread that puts the terciles near 0.15 and 0.30; coherence reached 0.41 on
gridded Dutch ortho and stayed under 0.24 elsewhere; mean ExG spanned
0.03-0.14; shadow fractions 0.00-0.18.
"""
from __future__ import annotations

from typing import Mapping

import numpy as np

HR_TEXTURE_PROVENANCE = "hr_texture_v1"

# Vegetation gate for the greenness phrase: same class group ccr.VEGETATED
# names, restated here so this module needs no import from the record layer.
VEGETATION_CLASSES = ("tree_cover", "shrubland", "grassland", "cropland")
VEGETATION_GATE_PROPORTION = 0.10

EDGE_LOW_T = 0.15        # below: low_detail   (smooth fields, open water)
EDGE_HIGH_T = 0.30       # above: high_detail  (urban fabric, fine parcels)
ORIENTATION_EDGE_FLOOR = 0.10   # no orientation phrase without edge signal
COHERENCE_GRID_T = 0.35  # mod-90 above: gridded or aligned; below: organic
COHERENCE_AXIS_T = 0.35  # mod-180 at/above: one axis dominates (`aligned`)
GREEN_MODERATE_T = 0.05  # mean chromatic ExG below this: sparse
GREEN_LUSH_T = 0.12      # above: lush
SHADOW_LUMA_T = 0.16     # a pixel darker than this luma counts as shadow
SHADOW_PHRASE_T = 0.15   # phrase only above this fraction ("long shadows")

_EPS = 1e-12


def _to_rgb_array(image) -> np.ndarray:
    """Any of: HxWx3 array (uint8 or float), HxW grey array, or a PIL image.
    Returns HxWx3 float64 in [0, 1]."""
    if not isinstance(image, np.ndarray):
        image = np.asarray(image.convert("RGB"))
    a = np.asarray(image, dtype=np.float64)
    if a.ndim == 2:
        a = np.stack([a, a, a], axis=2)
    if a.ndim != 3 or a.shape[2] < 3:
        raise ValueError(f"expected an RGB image, got shape {a.shape}")
    a = a[:, :, :3]
    if a.max() > 1.0:
        a = a / 255.0
    return a


def _sobel(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    p = np.pad(gray, 1, mode="edge")
    gx = ((p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:])
          - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2]))
    gy = ((p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:])
          - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:]))
    return gx, gy


def edge_density(gray: np.ndarray) -> float:
    gx, gy = _sobel(gray)
    return float(np.hypot(gx, gy).mean())


def orientation_coherence(gx: np.ndarray, gy: np.ndarray) -> float:
    """Resultant length of the gradient direction folded modulo 90 degrees,
    weighted by gradient magnitude. 1.0 = every edge shares one axis pair
    (a perfect grid), 0.0 = orientations cancel (organic layout)."""
    mag = np.hypot(gx, gy)
    weight = float(mag.sum())
    if weight <= _EPS:
        return 0.0
    theta = np.arctan2(gy, gx)
    resultant = (mag * np.exp(4j * theta)).sum() / weight
    return float(np.abs(resultant))


def axis_coherence(gx: np.ndarray, gy: np.ndarray) -> float:
    """Resultant length folded modulo 180 degrees. Two perpendicular axes of
    comparable weight cancel here (a grid reads near 0.0) while a single
    dominant orientation survives (stripes read near 1.0) - the
    disambiguator the mod-90 fold cannot provide."""
    mag = np.hypot(gx, gy)
    weight = float(mag.sum())
    if weight <= _EPS:
        return 0.0
    theta = np.arctan2(gy, gx)
    resultant = (mag * np.exp(2j * theta)).sum() / weight
    return float(np.abs(resultant))


def greenness(rgb: np.ndarray) -> float:
    """Mean chromatic excess-green: 3G/(R+G+B) - 1, in [-1, 2]."""
    total = rgb.sum(axis=2)
    g = np.divide(rgb[:, :, 1], total, out=np.full(total.shape, 1.0 / 3.0),
                  where=total > _EPS)
    return float((3.0 * g - 1.0).mean())


def shadow_fraction(rgb: np.ndarray) -> float:
    luma = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1]
            + 0.114 * rgb[:, :, 2])
    return float((luma < SHADOW_LUMA_T).mean())


def _edge_category(value: float) -> str:
    if value < EDGE_LOW_T:
        return "low_detail"
    if value < EDGE_HIGH_T:
        return "moderate_detail"
    return "high_detail"


def _orientation_category(coherence: float, axis: float,
                          edge: float) -> str | None:
    if edge < ORIENTATION_EDGE_FLOOR:
        return None
    if coherence < COHERENCE_GRID_T:
        return "organic_irregular"
    return "aligned" if axis >= COHERENCE_AXIS_T else "regular_grid"


def _green_category(value: float,
                    cover_proportions: Mapping[str, float] | None
                    ) -> str | None:
    if cover_proportions is None:
        return None
    vegetation = sum(float(cover_proportions.get(c, 0.0))
                     for c in VEGETATION_CLASSES)
    if vegetation < VEGETATION_GATE_PROPORTION:
        return None
    if value < GREEN_MODERATE_T:
        return "sparse_vegetation"
    if value < GREEN_LUSH_T:
        return "moderate_vegetation"
    return "lush_vegetation"


def _shadow_category(fraction: float) -> str | None:
    return "long_shadows" if fraction > SHADOW_PHRASE_T else None


def texture_stats(image,
                  cover_proportions: Mapping[str, float] | None = None
                  ) -> dict:
    """All four statistics for one crop. `image` is the 1024x1024 RGB PNG
    (PIL image or array); `cover_proportions` gates the greenness phrase and
    when omitted the greenness CATEGORY is None while the float still ships.
    A category of None means "do not phrase this", never "zero"."""
    rgb = _to_rgb_array(image)
    gray = rgb.mean(axis=2)
    gx, gy = _sobel(gray)
    edge = float(np.hypot(gx, gy).mean())
    coherence = orientation_coherence(gx, gy)
    axis = axis_coherence(gx, gy)
    green = greenness(rgb)
    shadow = shadow_fraction(rgb)
    return {
        "provenance": HR_TEXTURE_PROVENANCE,
        "edge_density": {"value": round(edge, 6),
                         "category": _edge_category(edge)},
        "orientation_coherence": {"value": round(coherence, 6),
                                  "mod180_value": round(axis, 6),
                                  "category": _orientation_category(
                                      coherence, axis, edge)},
        "greenness": {"value": round(green, 6),
                      "category": _green_category(green, cover_proportions)},
        "shadow_fraction": {"value": round(shadow, 6),
                            "category": _shadow_category(shadow)},
    }
