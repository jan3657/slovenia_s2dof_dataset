"""HR-assisted registration QC (spec §5.7): phase-correlation between the
HR aerial crop and its stored S2 stack, on the 10 m grid.

Everything here is QA/evaluation-only. The scores live in
qc_hr_assisted_v1/, a sidecar deployment-equivalent loaders never join
(§14 firewall) — they measure HR↔S2 alignment, which does not exist at
inference time.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

# The central 1020 m of the HR crop, block-averaged 10x, approximates the
# 10 m grid (1.96% GSD mismatch, irrelevant to a correlation peak).
_HR_TRIM = 1020
_BLOCK = 10


def hr_grey_10m(png_path: Path | str) -> np.ndarray:
    """float32 [102,102] grey block-mean of the central 1020x1020 px."""
    from PIL import Image

    rgb = np.asarray(Image.open(png_path).convert("L"), np.float32)
    off = (rgb.shape[0] - _HR_TRIM) // 2
    core = rgb[off:off + _HR_TRIM, off:off + _HR_TRIM]
    n = _HR_TRIM // _BLOCK
    return core.reshape(n, _BLOCK, n, _BLOCK).mean(axis=(1, 3)).astype(
        np.float32)


def phase_correlate(reference: np.ndarray, moving: np.ndarray
                    ) -> tuple[float, float, float]:
    """(dy, dx, score): the shift that moves `reference` onto `moving`,
    via windowed phase correlation with parabolic sub-pixel refinement.
    Score is the normalised correlation peak (0..1, higher = sharper)."""
    a = reference.astype(np.float64)
    b = moving.astype(np.float64)
    a = (a - a.mean()) / (a.std() + 1e-9)
    b = (b - b.mean()) / (b.std() + 1e-9)
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    fa = np.fft.fft2(a * win)
    fb = np.fft.fft2(b * win)
    cross = fa * np.conj(fb)
    cross /= np.abs(cross) + 1e-12
    corr = np.fft.ifft2(cross).real
    peak = np.unravel_index(np.argmax(corr), corr.shape)
    # With a unit-magnitude cross-spectrum the peak equals the coherent
    # phase fraction: 1.0 for identical content, ~1/sqrt(N) noise floor
    # for uncorrelated content. That IS the registration score.
    score = float(np.clip(corr[peak], 0.0, 1.0))

    def _sub(axis_idx: int, size: int) -> float:
        p = list(peak)
        centre = corr[tuple(p)]
        p[axis_idx] = (peak[axis_idx] - 1) % size
        left = corr[tuple(p)]
        p[axis_idx] = (peak[axis_idx] + 1) % size
        right = corr[tuple(p)]
        denom = 2 * centre - left - right
        return 0.0 if denom == 0 else 0.5 * (left - right) / denom

    dy = peak[0] + _sub(0, corr.shape[0])
    dx = peak[1] + _sub(1, corr.shape[1])
    if dy > corr.shape[0] / 2:
        dy -= corr.shape[0]
    if dx > corr.shape[1] / 2:
        dx -= corr.shape[1]
    # np.roll(x, +s) shows up as a peak at index +s: dy/dx are the shift of
    # `moving` relative to `reference`.
    return float(-dy), float(-dx), score
