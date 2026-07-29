"""The four content identifiers (design §7.3).

Each answers a different question, and they are deliberately not
interchangeable:

  source_file_sha256          exact file identity
  canonical_native_window_hash identical decode of identical stored pixels;
                              does NOT survive a provider's lossy re-encode
  canonical_crop_hash         our own output identity / pipeline reproducibility
  geo_identity                location + time, independent of all pixels

Near-duplicate detection under re-encoding needs perceptual hashing or
embeddings and is none of these.
"""
from __future__ import annotations

import hashlib
from datetime import date

import numpy as np

from data.aerial.types import NativeRead, TargetRead

NODATA_SENTINEL = 0


def source_file_sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _canonical_pixels(pixels: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """C-contiguous, invalid pixels replaced by the sentinel."""
    out = np.ascontiguousarray(pixels).copy()
    out[~valid] = NODATA_SENTINEL
    return out


def canonical_native_window_hash(read: NativeRead) -> str:
    h = hashlib.sha256()
    r = read.radiometry
    h.update(f"{r.dtype}|{r.bit_depth}|{','.join(r.band_order)}|{r.colour_space}".encode())
    px = _canonical_pixels(read.pixels, read.valid)
    h.update(str(px.shape).encode())
    h.update(px.tobytes(order="C"))
    h.update(np.ascontiguousarray(read.valid).tobytes(order="C"))
    return h.hexdigest()


def canonical_crop_hash(target: TargetRead) -> str:
    g = target.grid
    h = hashlib.sha256()
    h.update(f"{g.crs}|{g.width}x{g.height}|{g.gsd_m:.9f}".encode())
    h.update(",".join(f"{v:.9f}" for v in g.transform).encode())
    px = _canonical_pixels(target.pixels, target.valid)
    h.update(px.tobytes(order="C"))
    h.update(np.ascontiguousarray(target.valid).tobytes(order="C"))
    return h.hexdigest()


def geo_identity(
    crs: str,
    bbox: tuple[float, float, float, float],
    acquired_start: date | None,
    acquired_end: date | None,
    *,
    snap_m: float = 1.0,
) -> str:
    """Location + time key. Independent of pixels, provider and encoding.

    This is what cross-provider dedup and split-leak prevention (parent §10)
    need: the same ground on the same date from two programmes is one identity.
    """
    snapped = tuple(int(round(v / snap_m)) for v in bbox)
    start = acquired_start.isoformat() if acquired_start else "none"
    end = acquired_end.isoformat() if acquired_end else "none"
    key = f"{crs}|{snapped}|{start}|{end}"
    return hashlib.sha256(key.encode()).hexdigest()
