"""Watermark detection, per pyramid level (design §5.7, §8.1).

Watermarks are a route-and-level property, not a source property: basemap.at
burns a flight-year label into levels 17-18 and leaves 19-20 clean. A source
is rejected only if the level actually used for ingestion fails, so this check
must sample every candidate level in both urban and rural AOIs.

Detection method
----------------
A flight-year watermark is low-amplitude, near-uniform-luminance text
repeated on a regular lattice. That gives three properties a natural scene
does not have all at once:

1. **thin, high-local-contrast strokes** - pixels noticeably brighter than
   their own local median (glyph ink against the local background);
2. **near-neutral colour** - rendered labels are grey/white, not the
   saturated colour variation of vegetation, roofs or water;
3. **repetition** - the same small stroke shapes recur many times across
   the tile, whereas a road, roof ridge or field boundary is one long,
   large, spatially contiguous feature.

Any single one of these fires on ordinary orthophoto content (a concrete
road is neutral and high-contrast; a shadow edge is high-contrast). Only
the combination is watermark-specific, so the score is built by (a) taking
the neutral+bright residual mask, (b) connected-component labelling it and
keeping only *small, compact* components (thin strokes, not a long edge),
then (c) requiring that at least a handful of such components recur before
counting the pixels at all - a single stray compact blob is not "repeated
on a lattice". A small dilation on the surviving components accounts for
anti-aliased glyph ink that falls just under the brightness/neutrality cut.

When a `reference` NativeRead of the same shape covering the same ground at
a different (non-watermarked) level is supplied, the same pipeline runs on
the absolute difference image instead of the raw luminance-residual mask -
this is far more reliable because it removes all shared scene content and
leaves only the watermark itself (plus noise).
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import binary_dilation, find_objects, label, median_filter

from data.aerial.probe.checks import CheckResult
from data.aerial.types import NativeRead

WATERMARK_SCORE_THRESHOLD = 0.012
REQUIRED_AOIS = ("urban", "rural")

# Local-contrast / colour-neutrality thresholds for candidate stroke pixels.
_MEDIAN_WINDOW = 9
_BRIGHT_RESIDUAL = 12.0
_NEUTRAL_STD = 6.0

# A watermark glyph stroke is small and roughly square, not a long edge.
_MAX_COMPONENT_BBOX = 20
_MAX_COMPONENT_AREA = 80
# "Repeated on a regular lattice" - require several qualifying components
# before treating them as anything other than incidental, isolated content.
_MIN_REPEATS = 4
# Expand the confirmed watermark-stroke pixels to cover anti-aliased ink
# that falls just under the raw brightness/neutrality cut.
_DILATE_ITERS = 4


def _candidate_mask(residual: np.ndarray, neutral: np.ndarray) -> np.ndarray:
    return (residual > _BRIGHT_RESIDUAL) & neutral


def _lattice_score(mask: np.ndarray) -> float:
    """Fraction of pixels belonging to small, repeated, stroke-like components."""
    labelled, _ = label(mask, structure=np.ones((3, 3), dtype=bool))
    keep = np.zeros_like(mask)
    qualifying = 0
    for component_id, region in enumerate(find_objects(labelled), start=1):
        if region is None:
            continue
        height = region[0].stop - region[0].start
        width = region[1].stop - region[1].start
        component = labelled[region] == component_id
        if max(height, width) <= _MAX_COMPONENT_BBOX and component.sum() <= _MAX_COMPONENT_AREA:
            qualifying += 1
            keep[region][component] = True
    if qualifying < _MIN_REPEATS:
        return 0.0
    keep = binary_dilation(keep, iterations=_DILATE_ITERS)
    return float(np.mean(keep))


def _stroke_score(px: np.ndarray) -> float:
    """Score a single image against its own local median."""
    lum = px.astype(np.float64).mean(axis=2)
    background = median_filter(lum, size=_MEDIAN_WINDOW)
    residual = lum - background
    neutral = px.astype(np.float64).std(axis=2) < _NEUTRAL_STD
    return _lattice_score(_candidate_mask(residual, neutral))


def _difference_score(px: np.ndarray, reference_px: np.ndarray) -> float:
    """Score the absolute difference between two reads of the same ground."""
    diff = np.abs(px.astype(np.float64) - reference_px.astype(np.float64))
    mask = diff.mean(axis=2) > _BRIGHT_RESIDUAL
    return _lattice_score(mask)


def detect_watermark(read: NativeRead, reference: NativeRead | None = None) -> dict:
    """Score `read` for a lattice-repeated flight-year watermark.

    If `reference` is a NativeRead of the same shape covering the same
    ground at a clean level, the difference-image method is used - it is
    far more reliable than scoring a single image against its own local
    median, since it removes shared scene content entirely.
    """
    if reference is not None and reference.pixels.shape == read.pixels.shape:
        score = _difference_score(read.pixels, reference.pixels)
        method = "difference"
    else:
        score = _stroke_score(read.pixels)
        method = "stroke"
    return {"has_watermark": score > WATERMARK_SCORE_THRESHOLD, "score": score, "method": method}


def check_watermark_by_level(samples: dict[int, dict[str, NativeRead]]) -> CheckResult:
    """Measure watermark presence at every sampled level, in both AOIs.

    A level is dirty if either AOI shows a watermark - urban-only sampling
    would have missed a mark that only shows up over open/rural ground (or
    vice versa). Omitting an AOI at a level is a failure, not a pass: an
    unmeasured level cannot be certified clean.
    """
    by_level: dict[int, bool] = {}
    scores: dict[str, float] = {}
    missing: list[str] = []

    for level in sorted(samples):
        aois = samples[level]
        for needed in REQUIRED_AOIS:
            if needed not in aois:
                missing.append(f"level {level}: no {needed} sample")
        dirty = False
        for label_, read in aois.items():
            out = detect_watermark(read)
            scores[f"{level}:{label_}"] = out["score"]
            dirty = dirty or out["has_watermark"]
        by_level[level] = dirty

    clean = [lvl for lvl, dirty in sorted(by_level.items()) if not dirty]
    metrics = {"by_level": by_level, "clean_levels": clean, "scores": scores}

    if missing:
        return CheckResult("watermark_by_level", "fail",
                           "; ".join(missing) + " (both urban and rural are required)",
                           metrics)
    if not clean:
        return CheckResult("watermark_by_level", "fail",
                           "every sampled level carries a watermark", metrics)
    return CheckResult("watermark_by_level", "pass",
                       f"clean levels: {clean}", metrics)
