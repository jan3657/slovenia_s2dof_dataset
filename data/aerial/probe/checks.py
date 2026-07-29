"""Individual probe checks (design §8.1).

Each check is pure over already-fetched inputs, so the suite runs offline and
a failing check can be reproduced from a stored probe record. Checks verify
pixel semantics, metadata, fidelity and reproducibility - not merely that an
endpoint answered.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from data.aerial.types import NativeRead, SourceTile

GATING_CHECKS = ("reachability", "discovery", "native_read",
                 "pixel_semantics", "georeferencing")

FIDELITY_SAFE_PSNR_DB = 45.0
FIDELITY_LOSSY_PSNR_DB = 30.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # "pass" | "fail" | "skip"
    detail: str = ""
    metrics: dict = field(default_factory=dict)


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    a64, b64 = a.astype(np.float64), b.astype(np.float64)
    mse = float(np.mean((a64 - b64) ** 2))
    if mse == 0.0:
        return float("inf")
    return 10.0 * float(np.log10((255.0 ** 2) / mse))


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Global SSIM (single window). Sufficient for a route-level verdict."""
    a64, b64 = a.astype(np.float64).ravel(), b.astype(np.float64).ravel()
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = a64.mean(), b64.mean()
    va, vb = a64.var(), b64.var()
    cov = float(((a64 - mu_a) * (b64 - mu_b)).mean())
    return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2)) /
                 ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2)))


def check_native_read(read: NativeRead, *, expect_bands: int, expect_dtype: str,
                      expect_nodata) -> CheckResult:
    got_bands = read.pixels.shape[2]
    if got_bands != expect_bands:
        return CheckResult("native_read", "fail",
                           f"declared {expect_bands} bands, decoded {got_bands}")
    if str(read.pixels.dtype) != expect_dtype:
        return CheckResult("native_read", "fail",
                           f"declared dtype {expect_dtype}, decoded {read.pixels.dtype}")
    return CheckResult("native_read", "pass",
                       metrics={"shape": list(read.pixels.shape),
                                "dtype": str(read.pixels.dtype),
                                "nodata": read.radiometry.nodata})


def check_pixel_semantics(read: NativeRead, *, expect_band_order) -> CheckResult:
    if tuple(read.radiometry.band_order) != tuple(expect_band_order):
        return CheckResult("pixel_semantics", "fail",
                           f"declared band order {expect_band_order}, "
                           f"got {read.radiometry.band_order}")
    stds = [float(read.pixels[:, :, i].std()) for i in range(read.pixels.shape[2])]
    flat = [i for i, s in enumerate(stds) if s < 1e-6]
    if flat:
        return CheckResult("pixel_semantics", "fail",
                           f"constant band(s) at index {flat}", {"band_std": stds})
    return CheckResult("pixel_semantics", "pass", metrics={"band_std": stds})


def check_georeferencing(read: NativeRead, requested_bbox, *, tol_m: float = 1.0) -> CheckResult:
    a, _, c, _, e, f = read.provenance.transform
    h, w = read.pixels.shape[:2]
    xmin, ymax = c, f
    xmax, ymin = c + a * w, f + e * h
    got = (xmin, ymin, xmax, ymax)
    delta = [abs(g - r) for g, r in zip(got, requested_bbox)]
    if max(delta) > tol_m:
        return CheckResult("georeferencing", "fail",
                           f"corner displacement {max(delta):.3f} m exceeds {tol_m} m",
                           {"got_bbox": list(got), "requested_bbox": list(requested_bbox)})
    return CheckResult("georeferencing", "pass",
                       metrics={"max_corner_delta_m": max(delta)})


def check_radiometry(read: NativeRead) -> CheckResult:
    px = read.pixels
    sat = float(np.mean(px >= 254))
    dark = float(np.mean(px <= 1))
    if float(px.std()) < 1e-6:
        return CheckResult("radiometry", "fail", "image has no variance",
                           {"saturated_fraction": sat, "dark_fraction": dark})
    return CheckResult("radiometry", "pass",
                       metrics={"saturated_fraction": sat, "dark_fraction": dark,
                                "mean": float(px.mean()), "std": float(px.std())})


def check_overview_fidelity(overview_read: NativeRead, full_read: NativeRead,
                            target_gsd_m: float) -> CheckResult:
    a, b = overview_read.pixels, full_read.pixels
    if a.shape != b.shape:
        return CheckResult("overview_fidelity", "fail",
                           f"shape mismatch {a.shape} vs {b.shape}")
    p, s = psnr(a, b), ssim(a, b)
    if p >= FIDELITY_SAFE_PSNR_DB:
        cls, status = "safe", "pass"
    elif p >= FIDELITY_LOSSY_PSNR_DB:
        cls, status = "lossy", "pass"
    else:
        cls, status = "unusable", "fail"
    return CheckResult("overview_fidelity", status,
                       f"PSNR {p:.2f} dB, SSIM {s:.4f} -> {cls}",
                       {"psnr_db": p, "ssim": s, "classification": cls,
                        "target_gsd_m": target_gsd_m})


def check_reproducibility(current_hash: str, previous_hash: str | None,
                          previous_run_id: str | None) -> CheckResult:
    """Compare against the previous scheduled run - no wall-clock wait (§8.4)."""
    if previous_hash is None:
        return CheckResult("reproducibility", "pass", "first run for this route",
                           {"changed_since": None, "current_hash": current_hash})
    if previous_hash == current_hash:
        return CheckResult("reproducibility", "pass", "stable since previous run",
                           {"changed_since": None, "current_hash": current_hash})
    return CheckResult("reproducibility", "fail",
                       f"pixel hash changed since {previous_run_id}",
                       {"changed_since": previous_run_id, "current_hash": current_hash,
                        "previous_hash": previous_hash})


def check_metadata_completeness(tile: SourceTile, *, external_date_table: bool) -> CheckResult:
    if tile.acquired_precision in ("day", "month", "season", "year") and tile.acquired_start:
        return CheckResult("metadata_completeness", "pass",
                           metrics={"precision": tile.acquired_precision})
    if external_date_table:
        return CheckResult("metadata_completeness", "pass",
                           "service carries no usable date; external date table supplies it",
                           {"precision": tile.acquired_precision, "external_table": True})
    return CheckResult("metadata_completeness", "fail",
                       "no asset/tile-level acquisition date and no external date table "
                       "(parent §6, design §9)",
                       {"precision": tile.acquired_precision})


def check_throughput(bytes_moved: int, seconds: float, km2: float) -> CheckResult:
    if seconds <= 0:
        return CheckResult("throughput", "fail", "non-positive elapsed time")
    return CheckResult("throughput", "pass",
                       metrics={"bytes": bytes_moved, "seconds": seconds,
                                "mb_per_s": bytes_moved / seconds / 1e6,
                                "km2_per_hour": km2 / seconds * 3600.0})
