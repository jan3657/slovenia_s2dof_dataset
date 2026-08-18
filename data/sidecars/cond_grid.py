"""Shared grid operator for the 128x128 @ 8 m conditioning grid (spec §2.3).

Contract agreed with the ds/loader agent (2026-08-18), canonical copy to live at
semcond/loader/conditioning_grid.py on ds/loader; this file must stay
behaviourally identical (a parity test guards the vendored pairing once the
canonical module is committed).

Semantics frozen here:
- ``resample_bilinear`` samples the source raster at destination pixel
  CENTERS (pixel center = index + 0.5 under the affine). Affine tuples are
  rasterio-ordered: x = a*col + b*row + c, y = d*col + e*row + f.
- If ``src_crs != dst_crs`` the destination centers are pyproj-transformed
  (always_xy) into the source CRS first.
- ``src_valid`` (bool, True = valid) makes the bilinear mask-aware: weights
  are renormalised over valid in-bounds neighbours; a destination pixel with
  zero total weight is invalid and set to 0.
- Accumulation in float64, output float32 — pure elementwise numpy, so the
  result is bit-reproducible across thread/BLAS settings.
"""
from __future__ import annotations

import numpy as np
from pyproj import Transformer

GRID_OPERATOR_VERSION = "1.0"

COND_SIZE = 128
COND_GSD = 8.0


def conditioning_transform(bbox_west: float, bbox_north: float) -> tuple:
    """Affine of the 128x128 @ 8 m conditioning grid, exactly coincident with
    the 1024 m HR footprint anchored at (bbox_west, bbox_north) in the crop CRS."""
    return (COND_GSD, 0.0, float(bbox_west), 0.0, -COND_GSD, float(bbox_north))


def _invert_affine(t):
    a, b, c, d, e, f = (float(v) for v in t)
    det = a * e - b * d
    if det == 0.0:
        raise ValueError("singular affine")
    return e / det, -b / det, (b * f - c * e) / det, -d / det, a / det, (c * d - a * f) / det


def resample_bilinear(src, src_transform, dst_transform, *, src_crs=None,
                      dst_crs=None, src_valid=None, dst_shape=(COND_SIZE, COND_SIZE)):
    """Mask-aware bilinear resampling of ``src`` onto the destination grid.

    src: [H,W] or [...,H,W]; returns (out float32 [...,h,w], valid bool [h,w]).
    """
    src = np.asarray(src)
    if src.ndim < 2:
        raise ValueError(f"src must be at least 2-D, got {src.shape}")
    H, W = src.shape[-2], src.shape[-1]
    h, w = int(dst_shape[0]), int(dst_shape[1])

    a, b, c, d, e, f = (float(v) for v in dst_transform)
    jj, ii = np.meshgrid(np.arange(w, dtype=np.float64) + 0.5,
                         np.arange(h, dtype=np.float64) + 0.5)
    x = a * jj + b * ii + c
    y = d * jj + e * ii + f

    if src_crs is not None and dst_crs is not None and str(src_crs) != str(dst_crs):
        tr = Transformer.from_crs(dst_crs, src_crs, always_xy=True)
        x, y = tr.transform(x, y)
        x = np.asarray(x, np.float64)
        y = np.asarray(y, np.float64)

    ia, ib, ic, id_, ie, if_ = _invert_affine(src_transform)
    colf = ia * x + ib * y + ic
    rowf = id_ * x + ie * y + if_
    # fractional index coordinates between pixel centers
    u = colf - 0.5
    v = rowf - 0.5

    u0 = np.floor(u).astype(np.int64)
    v0 = np.floor(v).astype(np.int64)
    fu = u - u0
    fv = v - v0

    out_shape = src.shape[:-2] + (h, w)
    acc = np.zeros(out_shape, np.float64)
    wacc = np.zeros((h, w), np.float64)

    if src_valid is not None:
        src_valid = np.asarray(src_valid, bool)
        if src_valid.shape != (H, W):
            raise ValueError(f"src_valid must be [H,W]={H,W}, got {src_valid.shape}")

    flat = src.reshape(src.shape[:-2] + (H * W,)).astype(np.float64, copy=False)
    for dv, du, wgt in ((0, 0, (1 - fv) * (1 - fu)), (0, 1, (1 - fv) * fu),
                        (1, 0, fv * (1 - fu)), (1, 1, fv * fu)):
        rr = v0 + dv
        cc = u0 + du
        inb = (rr >= 0) & (rr < H) & (cc >= 0) & (cc < W)
        rrc = np.clip(rr, 0, H - 1)
        ccc = np.clip(cc, 0, W - 1)
        if src_valid is not None:
            inb = inb & src_valid[rrc, ccc]
        wq = np.where(inb, wgt, 0.0)
        vals = flat[..., (rrc * W + ccc).ravel()].reshape(out_shape)
        acc += vals * wq
        wacc += wq

    valid = wacc > 0.0
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(valid, acc / np.where(valid, wacc, 1.0), 0.0)
    return out.astype(np.float32), valid


# alias matching the ds/loader canonical name
resample_to_conditioning_grid = resample_bilinear


def utm_epsg_for_lonlat(lon: float, lat: float) -> str:
    zone = min(60, max(1, int((lon + 180.0) // 6) + 1))
    return f"EPSG:{(32600 if lat >= 0 else 32700) + zone}"


def s2_utm_grid_for_bbox(bbox, crs, margin_m: float = 20.0, gsd: float = 10.0):
    """The true Sentinel-2 10 m sampling grid covering a crop footprint.

    S2 L2A rasters are pixel-aligned to ``gsd``-metre multiples of their UTM
    zone; the zone is derived deterministically from the crop centroid (WGS84
    UTM). Returns (epsg_str, transform, (height, width)) covering the bbox
    plus ``margin_m`` on every side.
    """
    west, south, east, north = (float(v) for v in bbox)
    to_ll = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lon, lat = to_ll.transform((west + east) / 2.0, (south + north) / 2.0)
    epsg = utm_epsg_for_lonlat(lon, lat)

    tr = Transformer.from_crs(crs, epsg, always_xy=True)
    # corners + edge midpoints (projection curvature can bow the edges out)
    xs = [west, east, west, east, (west + east) / 2, (west + east) / 2, west, east]
    ys = [south, south, north, north, south, north, (south + north) / 2, (south + north) / 2]
    ux, uy = tr.transform(xs, ys)
    xmin, xmax = min(ux) - margin_m, max(ux) + margin_m
    ymin, ymax = min(uy) - margin_m, max(uy) + margin_m

    x0 = np.floor(xmin / gsd) * gsd
    y1 = np.ceil(ymax / gsd) * gsd
    w = int(np.ceil((xmax - x0) / gsd))
    h = int(np.ceil((y1 - ymin) / gsd))
    transform = (gsd, 0.0, float(x0), 0.0, -gsd, float(y1))
    return epsg, transform, (h, w)
