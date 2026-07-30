"""The only reprojection and resampling in the pipeline (design §7.2).

Keeping this in one place makes the area-antialiasing rule from parent §4
auditable, and lets it be tested without a network. The valid mask travels
through the same kernel as the pixels, so partial coverage and source borders
become measurable rather than assumed.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np
from rasterio.crs import CRS as RioCRS
from rasterio.transform import Affine
from rasterio.warp import Resampling, reproject

from data.aerial.types import GridSpec, NativeRead, TargetRead

# An output pixel needs at least this fraction of valid input area to be trusted.
MIN_VALID_FRACTION = 0.5


class ResampleError(ValueError):
    pass


def grid_for_bbox(
    crs: str, bbox: tuple[float, float, float, float], gsd_m: float
) -> GridSpec:
    xmin, ymin, xmax, ymax = bbox
    width = int(round((xmax - xmin) / gsd_m))
    height = int(round((ymax - ymin) / gsd_m))
    if width <= 0 or height <= 0:
        raise ResampleError(f"bbox {bbox} at {gsd_m} m yields empty grid")
    return GridSpec(crs=crs, transform=(gsd_m, 0.0, xmin, 0.0, -gsd_m, ymax),
                    width=width, height=height, gsd_m=gsd_m)


def _overlap_weights(n_in: int, n_out: int, factor: float) -> np.ndarray:
    """Overlap length, in source-pixel units, between each output cell's
    extent ``[i*factor, (i+1)*factor)`` and each source pixel's extent
    ``[r, r+1)``.

    Returns an ``(n_out, n_in)`` matrix whose rows sum to `factor` (less at a
    boundary that runs past the input). This is what turns downsampling into
    true area weighting for non-integer factors, instead of rounding block
    edges to whole source pixels and silently assigning each source pixel
    wholly to one output cell.
    """
    starts_out = np.arange(n_out, dtype=np.float64) * factor
    ends_out = starts_out + factor
    starts_in = np.arange(n_in, dtype=np.float64)
    ends_in = starts_in + 1.0
    lo = np.maximum(starts_out[:, None], starts_in[None, :])
    hi = np.minimum(ends_out[:, None], ends_in[None, :])
    return np.clip(hi - lo, 0.0, None)


def area_downsample(
    pixels: np.ndarray, valid: np.ndarray, factor: float
) -> tuple[np.ndarray, np.ndarray]:
    """Area-average by `factor`. Invalid pixels are excluded from the mean.

    Each source pixel contributes to every overlapping output cell in exact
    proportion to the overlap area (`_overlap_weights`) — for a non-integer
    factor a source pixel can straddle two output cells and split its weight
    between them, rather than being rounded wholly into one.

    factor >= 1 only: this function never invents detail.
    """
    if factor < 1.0:
        raise ResampleError(f"factor must be >= 1 (got {factor}); upsampling is forbidden")
    h, w, c = pixels.shape
    out_h, out_w = max(1, int(h / factor)), max(1, int(w / factor))

    wy = _overlap_weights(h, out_h, factor)  # (out_h, h)
    wx = _overlap_weights(w, out_w, factor)  # (out_w, w)

    m = valid.astype(np.float64)                          # (h, w)
    weighted = pixels.astype(np.float64) * m[:, :, None]  # (h, w, c)

    # numerator[i, j, :] = sum_r sum_k wy[i, r] * wx[j, k] * weighted[r, k, :]
    tmp = np.tensordot(wy, weighted, axes=(1, 0))   # (out_h, w, c)
    numerator = np.tensordot(tmp, wx, axes=(1, 1))  # (out_h, c, out_w)
    numerator = np.moveaxis(numerator, 1, 2)        # (out_h, out_w, c)

    tmp_cov = np.tensordot(wy, m, axes=(1, 0))      # (out_h, w)
    denom = np.tensordot(tmp_cov, wx, axes=(1, 1))  # (out_h, out_w) -- valid-weighted area

    cov_frac = denom / (factor * factor)
    out_valid = cov_frac >= MIN_VALID_FRACTION
    safe_denom = np.where(denom > 0, denom, 1.0)[:, :, None]
    acc = np.where(denom[:, :, None] > 0, numerator / safe_denom, 0.0)

    out = np.where(out_valid[:, :, None], acc, 0.0)
    if np.issubdtype(pixels.dtype, np.integer):
        info = np.iinfo(pixels.dtype)
        out = np.clip(np.round(out), info.min, info.max)
    return out.astype(pixels.dtype), out_valid


def _same_crs(a: str, b: str) -> bool:
    if a == b:
        return True
    try:
        return RioCRS.from_user_input(a) == RioCRS.from_user_input(b)
    except Exception:                                    # noqa: BLE001
        return False


def _extent_fraction(read: NativeRead, target: GridSpec) -> np.ndarray | None:
    """Fraction of each target pixel covered by this read's OWN ground extent.

    `reproject` with `Resampling.average` spills one destination pixel past
    the edge of its source: a dst pixel just outside the read still receives
    the read's edge value at full weight. Harmless for a single read (the
    spill lands outside the crop, or on ground nothing else claims); fatal for
    a MOSAIC, where the spill from the tile on the other side of a seam blends
    into a pixel that lies wholly inside its neighbour - a 1 px smear along
    every seam and, worse, coverage counted twice there.

    Multiplying both the coverage and the value contribution by this fraction
    confines each read to its own rectangle exactly, and for a pixel genuinely
    straddling the seam it is the correct area weight, so the two tiles' means
    combine in proportion to the ground each really supplies.

    Returns None - meaning "no clipping, keep the warper's own answer" - when
    the read is not axis-aligned in the target's CRS, since then its footprint
    is not a rectangle on this grid and any axis-aligned box would OVERSTATE
    it. That is the cross-CRS single-read case; design D1 mosaics are always
    in the product's one native CRS.
    """
    if not _same_crs(read.provenance.crs, target.crs):
        return None
    sa, sb, sc, sd, se, sf = read.provenance.transform
    ga, gb, gc, gd, ge, gf = target.transform
    if sb or sd or gb or gd or sa <= 0 or se >= 0 or ga <= 0 or ge >= 0:
        return None
    h, w = read.pixels.shape[:2]
    x0, x1 = sc, sc + sa * w
    y1, y0 = sf, sf + se * h                       # sf is the read's ymax
    xs = gc + ga * np.arange(target.width + 1, dtype=np.float64)
    ys = gf + ge * np.arange(target.height + 1, dtype=np.float64)
    fx = np.clip(np.minimum(xs[1:], x1) - np.maximum(xs[:-1], x0), 0.0, None) / ga
    fy = np.clip(np.minimum(ys[:-1], y1) - np.maximum(ys[1:], y0), 0.0, None) / -ge
    return fy[:, None] * fx[None, :]


def to_target_grid(reads: Sequence[NativeRead], target: GridSpec) -> TargetRead:
    """Reproject and area-resample every read onto `target`, merging coverage.

    Each read's pixels are weighted by its own `valid` mask *before* being
    reprojected, so an invalid source pixel contributes nothing to the
    composited value even when enough of its neighbours are valid to clear
    `MIN_VALID_FRACTION` — the value kernel and the coverage kernel share the
    same weighting, exactly as `area_downsample` does for the single-read
    case. The composited value is then normalized by the reprojected
    coverage itself (not by the read count), so it reflects a genuine
    valid-area-weighted mean across however many reads contribute.

    This is what lets a crop cell be MOSAICKED from several adjacent source
    tiles - the case where a product's tiles are smaller than the 1024 m crop
    cell (swisstopo publishes 1 km items). All reads must already be in the
    target CRS's own resolution regime: nothing here upsamples, and for a
    same-CRS mosaic the `reproject` call is a pure area downsample, never a
    warp.
    """
    if not reads:
        raise ResampleError("no reads supplied")

    for r in reads:
        if r.provenance.delivered_gsd_m > target.gsd_m * 1.001:
            raise ResampleError(
                f"read is coarser ({r.provenance.delivered_gsd_m} m) than the target "
                f"({target.gsd_m} m); upsampling into the corpus is forbidden (parent §4)")

    bands = reads[0].pixels.shape[2]
    dst_weighted = np.zeros((target.height, target.width, bands), np.float64)
    dst_cov = np.zeros((target.height, target.width), np.float64)
    dst_transform = Affine(*target.transform)

    for r in reads:
        src_transform = Affine(*r.provenance.transform)
        valid_f = r.valid.astype(np.float64)
        weighted_px = r.pixels.astype(np.float64) * valid_f[:, :, None]
        # The share of each target pixel this read is ENTITLED to. None means
        # "the warper's own answer", for a read whose footprint is not a
        # rectangle on this grid.
        share = _extent_fraction(r, target)

        cov_out = np.zeros((target.height, target.width), np.float64)
        reproject(
            source=valid_f, destination=cov_out,
            src_transform=src_transform, src_crs=r.provenance.crs,
            dst_transform=dst_transform, dst_crs=target.crs,
            resampling=Resampling.average, src_nodata=None, dst_nodata=0.0,
        )
        if share is not None:
            cov_out *= share
        dst_cov += cov_out

        for b in range(bands):
            band_out = np.zeros((target.height, target.width), np.float64)
            reproject(
                source=weighted_px[:, :, b],
                destination=band_out,
                src_transform=src_transform, src_crs=r.provenance.crs,
                dst_transform=dst_transform, dst_crs=target.crs,
                resampling=Resampling.average, src_nodata=None, dst_nodata=0.0,
            )
            if share is not None:
                band_out *= share
            dst_weighted[:, :, b] += band_out

    # Coverage is a property of the GROUND, not of how many files it arrived
    # in: `dst_cov` already accumulates the valid source AREA landing in each
    # output pixel, so a pixel covered by one read of four is fully covered.
    # Dividing by the read count (as this once did) reported 1/N coverage for
    # a crop mosaicked from N disjoint tiles and failed every crop assembled
    # from three or more - the swisstopo case.
    #
    # The one thing this sum cannot see is the SAME ground delivered twice:
    # two reads that overlap on the ground and are each partly invalid there
    # sum their coverage and can clear the minimum on a pixel that is really
    # below it. Callers must therefore pass reads that partition the crop -
    # `corpus.fetch` clips each read to its own tile's declared extent - and
    # the pool only admits a crop whose tile extents cover it.
    valid = dst_cov >= MIN_VALID_FRACTION
    safe_cov = np.where(dst_cov > 0, dst_cov, 1.0)[:, :, None]
    pixels = np.where(dst_cov[:, :, None] > 0, dst_weighted / safe_cov, 0.0)

    ref_dtype = reads[0].pixels.dtype
    if np.issubdtype(ref_dtype, np.integer):
        info = np.iinfo(ref_dtype)
        pixels = np.clip(np.round(pixels), info.min, info.max)
    pixels = np.where(valid[:, :, None], pixels, 0).astype(ref_dtype)

    return TargetRead(pixels=pixels, valid=valid, grid=target,
                      provenances=tuple(r.provenance for r in reads))
