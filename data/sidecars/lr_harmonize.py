"""Harmonisation fitting + noise calibration for lr_synth_v2 (spec §4.5-4.6).

Fits, per HR provider, a per-band monotonic quantile map from the stage-4
synthetic output (linear light) toward the real Sentinel-2 burst-frame
reflectance domain on the conditioning grid, with a pooled-shrinkage fallback
for low-support providers: with n = provider pixel support and n0 the
shrinkage constant, both quantile vectors are blended q ← w·q_provider +
(1-w)·q_pooled with w = n/(n+n0). Noise σ is calibrated per band from
temporal first differences of consecutive burst frames (flat, valid pixels;
MAD-robust; conservative low percentile across crops).

Fitting uses TRAIN-split crops only; targets are BOA-offset-corrected valid
pixels (both enforced by the caller, scripts/lr_synth_fit_harmonisation.py).
"""
from __future__ import annotations

import numpy as np

BANDS = 3


def _band_quantiles(bands: list[np.ndarray], levels: np.ndarray) -> np.ndarray:
    return np.stack([np.quantile(np.asarray(b, np.float64), levels)
                     for b in bands])


def fit_quantile_maps(synth_by_provider: dict, target_by_provider: dict, *,
                      n_quantiles: int = 1001, n0_pixels: float = 5e6) -> dict:
    """Fit per-provider monotone quantile maps with pooled shrinkage.

    synth_by_provider / target_by_provider: {source_id: [r_pixels, g, b]}
    (1-D arrays of valid pixels). Providers missing from the target dict get
    the pooled target (recorded in support.target_source).
    """
    levels = np.linspace(0.0, 1.0, n_quantiles)

    pool_synth = [np.concatenate([v[c] for v in synth_by_provider.values()])
                  for c in range(BANDS)]
    pool_target = [np.concatenate([v[c] for v in target_by_provider.values()])
                   for c in range(BANDS)]
    q_pool_s = _band_quantiles(pool_synth, levels)
    q_pool_t = _band_quantiles(pool_target, levels)

    providers, support = {}, {}
    for p, synth in synth_by_provider.items():
        # support = real-S2 target pixels for this provider: that is the
        # scarce evidence a provider-specific map rests on (synth pixels are
        # generated at will and never the binding constraint)
        has_target = p in target_by_provider
        n = int(sum(len(b) for b in target_by_provider[p])) if has_target else 0
        w = n / (n + float(n0_pixels))
        q_p_s = _band_quantiles(synth, levels)
        q_p_t = (_band_quantiles(target_by_provider[p], levels)
                 if has_target else q_pool_t)
        src = w * q_p_s + (1 - w) * q_pool_s
        dst = w * q_p_t + (1 - w) * q_pool_t
        src = np.maximum.accumulate(src, axis=1)
        dst = np.maximum.accumulate(dst, axis=1)
        providers[p] = {"src_q": src.tolist(), "dst_q": dst.tolist()}
        support[p] = {"n_pixels": n, "shrinkage_w": float(w),
                      "target_source": "provider" if has_target else "pooled"}
    return {"providers": providers, "support": support,
            "n_quantiles": n_quantiles, "n0_pixels": float(n0_pixels)}


def calibrate_noise_sigma(crops: list, *, flat_frac: float = 0.5,
                          agg_percentile: float = 25.0) -> list[float]:
    """Per-band noise σ from temporal first differences of burst-frame pairs.

    crops: [(f1 [3,H,W], f2 [3,H,W], valid [H,W]), ...] in reflectance.
    Per pair/band: d = (f1-f2)/√2 restricted to valid AND flat pixels (lowest
    ``flat_frac`` of the gradient magnitude of f1), estimated MAD-robustly so
    genuine content change is rejected; the per-band σ is the
    ``agg_percentile``-th percentile over pairs — deliberately conservative
    (spec: "conservative calibrated Gaussian noise").
    """
    per_band: list[list[float]] = [[] for _ in range(BANDS)]
    for f1, f2, valid in crops:
        est = noise_sigma_from_pair(f1, f2, valid, flat_frac=flat_frac)
        for c in range(BANDS):
            if est[c] is not None:
                per_band[c].append(est[c])
    return aggregate_noise_sigma(per_band, agg_percentile=agg_percentile)


def noise_sigma_from_pair(f1, f2, valid, *, flat_frac: float = 0.5):
    """Per-band σ estimates for ONE frame pair (None where unusable).

    Streaming building block for the corpus-scale fit: callers keep only the
    3 floats per pair, never the frames."""
    f1 = np.asarray(f1, np.float64)
    f2 = np.asarray(f2, np.float64)
    valid = np.asarray(valid, bool)
    out: list[float | None] = []
    for c in range(BANDS):
        gy, gx = np.gradient(f1[c])
        grad = np.hypot(gy, gx)
        thresh = np.quantile(grad[valid], flat_frac)
        sel = valid & (grad <= thresh)
        if sel.sum() < 100:
            out.append(None)
            continue
        d = (f1[c][sel] - f2[c][sel]) / np.sqrt(2.0)
        # two-pass: MAD scale, then trim genuine content change (>4σ0)
        # and take the std of what survives
        mad = np.median(np.abs(d - np.median(d)))
        sigma0 = 1.4826 * float(mad)
        if sigma0 <= 0:
            out.append(None)
            continue
        core = d[np.abs(d - np.median(d)) < 4.0 * sigma0]
        out.append(float(core.std()) if len(core) >= 100 else None)
    return out


def aggregate_noise_sigma(per_band: list[list[float]],
                          agg_percentile: float = 25.0) -> list[float]:
    return [float(np.percentile(v, agg_percentile)) if v else 0.0
            for v in per_band]
