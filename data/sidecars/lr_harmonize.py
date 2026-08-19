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


# ── v2.1 noise calibration: spatial flat-region residuals ────────────────────
# HP-residual variance of real burst frames on the conditioning grid is
# noise-dominated on clean flat pixels; fit varHP(signal) = a' + b'·signal,
# then divide by the measured HP shrink c² of the injected correlated unit
# field so that build-time σ(x) = sqrt(a + b·x) reproduces the real HP
# statistics after the stage-4 resample.

NOISE_BIN_EDGES = [0.0, 0.02, 0.04, 0.06, 0.08, 0.10, 0.14, 0.18,
                   0.25, 0.35, 0.60]


def hp_residual(img, size: int = 5):
    from scipy.ndimage import uniform_filter
    f = np.asarray(img, np.float64)
    return f - uniform_filter(f, size), uniform_filter(f, size)


def hp_var_profile(frame, mask, *, edges=NOISE_BIN_EDGES, flat_frac=0.3):
    """Per-band binned robust HP-residual variance for ONE real frame.

    Returns var [3, nbins] (NaN where support < 300 px). Robust scale =
    (1.4826·MAD)² so residual scene texture inflates it minimally.
    """
    edges = np.asarray(edges, np.float64)
    nb = len(edges) - 1
    out = np.full((BANDS, nb), np.nan)
    mask = np.asarray(mask, bool).copy()
    mask[:3, :] = mask[-3:, :] = mask[:, :3] = mask[:, -3:] = False
    for c in range(BANDS):
        hp, m5 = hp_residual(frame[c])
        gy, gx = np.gradient(np.asarray(frame[c], np.float64))
        grad = np.hypot(gy, gx)
        if mask.sum() < 500:
            continue
        sel = mask & (grad <= np.quantile(grad[mask], flat_frac))
        idx = np.digitize(m5[sel], edges) - 1
        r = hp[sel]
        for b in range(nb):
            v = r[idx == b]
            if len(v) >= 300:
                mad = np.median(np.abs(v - np.median(v)))
                out[c, b] = (1.4826 * mad) ** 2
    return out


def fit_signal_dependent_noise(profiles, *, edges=NOISE_BIN_EDGES,
                               agg_percentile=25.0):
    """profiles: [N,3,nbins] per-frame binned variances → (a', b') per band.

    Per bin, the ``agg_percentile``-th percentile across frames (conservative,
    noise-floor-seeking), then weighted non-negative least squares of
    var = a' + b'·center.
    """
    P = np.asarray(profiles, np.float64)
    edges = np.asarray(edges, np.float64)
    centers = 0.5 * (edges[:-1] + edges[1:])
    a_out, b_out = [], []
    for c in range(BANDS):
        with np.errstate(all="ignore"):
            var = np.nanpercentile(P[:, c, :], agg_percentile, axis=0)
            wgt = np.sum(~np.isnan(P[:, c, :]), axis=0).astype(np.float64)
        ok = ~np.isnan(var) & (wgt > 0)
        x, y, w = centers[ok], var[ok], wgt[ok]
        if len(x) < 2:
            a_out.append(float(np.nansum(var * wgt) / max(wgt.sum(), 1)))
            b_out.append(0.0)
            continue
        W = w.sum()
        mx = (w * x).sum() / W
        my = (w * y).sum() / W
        cov = (w * (x - mx) * (y - my)).sum()
        varx = (w * (x - mx) ** 2).sum()
        b = max(cov / varx, 0.0) if varx > 0 else 0.0
        a = max(my - b * mx, 0.0)
        a_out.append(float(a))
        b_out.append(float(b))
    return a_out, b_out


def hp_shrink_of_unit_field(w_cond):
    """HP-residual std of an (already unit-std) injected correlated field."""
    hp, _ = hp_residual(w_cond)
    return float(hp[3:-3, 3:-3].std())


def hp_pair_var_profile(f1, f2, mask, *, edges=NOISE_BIN_EDGES):
    """Binned variance of the HP-filtered TEMPORAL difference of two
    co-gridded frames — static scene texture cancels exactly, the HP filter
    removes smooth temporal change (BRDF, illumination, phenology), so the
    estimate approaches the sensor-noise floor. Returns var [3, nbins]
    (per-frame units: the /2 for the two-frame difference is applied)."""
    edges = np.asarray(edges, np.float64)
    nb = len(edges) - 1
    out = np.full((BANDS, nb), np.nan)
    mask = np.asarray(mask, bool).copy()
    mask[:3, :] = mask[-3:, :] = mask[:, :3] = mask[:, -3:] = False
    if mask.sum() < 500:
        return out
    for c in range(BANDS):
        hp1, m5 = hp_residual(np.asarray(f1[c], np.float64))
        hp2, _ = hp_residual(np.asarray(f2[c], np.float64))
        d = (hp1 - hp2)[mask] / np.sqrt(2.0)
        idx = np.digitize(m5[mask], edges) - 1
        for b in range(nb):
            v = d[idx == b]
            if len(v) >= 300:
                mad = np.median(np.abs(v - np.median(v)))
                out[c, b] = (1.4826 * mad) ** 2
    return out
