"""Fidelity metrics for lr_synth_v2 (spec §4 "Required fidelity").

Pure metric functions over [H,W] float arrays; the sampling/report CLI lives
in scripts/lr_synth_fidelity.py. Conventions: spatial frequency is in
cycles/pixel of the 128×128 conditioning grid (Nyquist 0.5); the spec's
"excess spectral power above ~0.4 cycles/px" is measured by
``hf_power_fraction(..., f0=0.4)`` and the synth/real ratio of it.
"""
from __future__ import annotations

import numpy as np

from data.sidecars import cond_grid, lr_synth


def radial_power_spectrum(img: np.ndarray, nbins: int = 64):
    """Hann-windowed 2-D periodogram, radially averaged.

    Returns (freq_centers cycles/px [nbins], mean power [nbins]).
    """
    a = np.asarray(img, np.float64)
    a = a - a.mean()
    h, w = a.shape
    win = np.hanning(h)[:, None] * np.hanning(w)[None, :]
    ps = np.abs(np.fft.fftshift(np.fft.fft2(a * win))) ** 2
    fy = np.fft.fftshift(np.fft.fftfreq(h))
    fx = np.fft.fftshift(np.fft.fftfreq(w))
    r = np.hypot(fy[:, None], fx[None, :])
    edges = np.linspace(0.0, 0.5 * np.sqrt(2), nbins + 1)
    idx = np.digitize(r.ravel(), edges) - 1
    idx = np.clip(idx, 0, nbins - 1)
    power = np.bincount(idx, weights=ps.ravel(), minlength=nbins)
    count = np.bincount(idx, minlength=nbins)
    with np.errstate(invalid="ignore"):
        mean = np.where(count > 0, power / np.maximum(count, 1), 0.0)
    centers = 0.5 * (edges[:-1] + edges[1:])
    return centers, mean


def hf_power_fraction(freqs: np.ndarray, power: np.ndarray, f0: float = 0.4) -> float:
    """Fraction of total (non-DC) spectral power at radial frequency > f0."""
    p = np.asarray(power, np.float64)
    tot = p.sum()
    if tot <= 0:
        return 0.0
    return float(p[np.asarray(freqs) > f0].sum() / tot)


def edge_energy(img: np.ndarray) -> np.ndarray:
    """Per-pixel gradient magnitude (central differences), flattened."""
    gy, gx = np.gradient(np.asarray(img, np.float64))
    return np.hypot(gy, gx).ravel()


def quantiles(x: np.ndarray, q: np.ndarray | None = None):
    q = np.linspace(0, 1, 201) if q is None else q
    return q, np.quantile(np.asarray(x, np.float64).ravel(), q)


def wasserstein1(a: np.ndarray, b: np.ndarray, n: int = 512) -> float:
    """W1 distance via equal-mass quantile matching."""
    q = (np.arange(n) + 0.5) / n
    qa = np.quantile(np.asarray(a, np.float64).ravel(), q)
    qb = np.quantile(np.asarray(b, np.float64).ravel(), q)
    return float(np.abs(qa - qb).mean())


def effective_psf(bbox=(380928.0, 121856.0, 381952.0, 122880.0),
                  crs: str = "EPSG:3794", band: int = 0, n_phases: int = 4):
    """Measure the chain's effective PSF (stages 2-4) on the conditioning grid.

    Impulses of unit amplitude are placed at ``n_phases``² sub-8 m-phase
    offsets around the crop center; responses are averaged after recentering
    on their peak. Returns (kernel [33,33] on the 8 m grid, fwhm_m).
    """
    west, south, east, north = bbox
    acc = np.zeros((33, 33), np.float64)
    for iy in range(n_phases):
        for ix in range(n_phases):
            hr = np.zeros((1024, 1024, 3), np.uint8)
            r = 512 + iy * 2  # sub-cond-pixel phases (8 m = 8 HR px)
            c = 512 + ix * 2
            hr[r, c] = 255
            out = lr_synth.degrade_stage14(hr, bbox, crs, "si_dof")
            resp = out["cond_linear"][band].astype(np.float64)
            pk = np.unravel_index(np.argmax(resp), resp.shape)
            pr = np.clip(pk[0], 16, 111)
            pc = np.clip(pk[1], 16, 111)
            acc += resp[pr - 16:pr + 17, pc - 16:pc + 17]
    k = acc / acc.sum()
    # FWHM from the radially-averaged profile, in metres (8 m / cond px)
    prof = k[16, :]
    half = prof.max() / 2.0
    above = np.where(prof >= half)[0]
    fwhm_px = (above[-1] - above[0] + 1) if len(above) else 0
    return k, float(fwhm_px * cond_grid.COND_GSD)


def s2_burst_to_cond(npz: dict, bbox, crs):
    """Real burst frames (s2stack schema) → RGB reflectance on the cond grid.

    Returns (frames [F,3,128,128] float32, valid [F,128,128] bool); F = valid
    burst frames. Applies the recorded BOA offset, /10000, and the SAME shared
    operator lr_synth stage 4 uses.
    """
    b10 = np.asarray(npz["b10"])          # [10,4,128,128] B02,B03,B04,B08
    slot = np.asarray(npz["slot_type"]).astype(str)
    fval = np.asarray(npz["frame_valid"]).astype(bool)
    cov = np.asarray(npz["coverage_10m"]).astype(np.uint8)
    off = np.asarray(npz["boa_add_offset"]).astype(np.int64)
    t10 = tuple(float(v) for v in np.asarray(npz["transform_10m"]))
    crs10 = str(npz["crs_10m"])
    t_cond = cond_grid.conditioning_transform(bbox[0], bbox[3])

    frames, valids = [], []
    for i in range(b10.shape[0]):
        if slot[i] != "near" or not fval[i]:
            continue
        dn = b10[i].astype(np.int64)
        refl = np.clip((dn + off[i]) / 10000.0, 0.0, None).astype(np.float32)
        vmask = (cov[i] > 0) & (dn > 0).all(axis=0)
        rgb = refl[[2, 1, 0]]             # B04,B03,B02 = R,G,B
        out, v = cond_grid.resample_bilinear(
            rgb, t10, t_cond, src_crs=crs10, dst_crs=crs,
            src_valid=vmask, dst_shape=(128, 128))
        frames.append(out)
        valids.append(v)
    if not frames:
        return (np.zeros((0, 3, 128, 128), np.float32),
                np.zeros((0, 128, 128), bool))
    return np.stack(frames), np.stack(valids)


# SCL classes: 0 nodata, 1 saturated, 3 cloud shadow, 8/9 cloud, 10 cirrus,
# 11 snow — excluded from any radiometric fit; 6 water handled separately.
SCL_BAD = (0, 1, 3, 8, 9, 10, 11)
SCL_WATER_SNOW = (6, 11)


def _mask20_to_cond(mask20, t20, crs20, bbox, crs):
    """20 m bool mask → conditioning grid (bilinear on {0,1}, ≥0.5)."""
    t_cond = cond_grid.conditioning_transform(bbox[0], bbox[3])
    out, v = cond_grid.resample_bilinear(
        mask20.astype(np.float32), t20, t_cond, src_crs=crs20, dst_crs=crs,
        dst_shape=(128, 128))
    return (out >= 0.5) & v


def burst_masks_cond(npz: dict, bbox, crs, cloudprob_max: int = 30):
    """Per-burst-frame fit masks on the conditioning grid (audit fix 1).

    Returns (clean [F,128,128], land [128,128], clean_any [F,128,128])
    aligned with the frames from ``s2_burst_to_cond``: ``clean[f]`` drops
    that frame's SCL cloud/shadow/cirrus/snow/saturated pixels and
    cloudprob > threshold, plus water; ``land`` is the majority vote over
    frames that a pixel is neither water nor snow (applies to the synthetic
    side of a fit, where clouds do not exist but water/snow radiometry must
    not be learned). ``clean_any[f]`` is ``clean[f]`` WITH water kept — the
    noise-calibration mask, where calm water is the flattest anchor.
    """
    slot = np.asarray(npz["slot_type"]).astype(str)
    fval = np.asarray(npz["frame_valid"]).astype(bool)
    scl = np.asarray(npz["scl"])
    cp = np.asarray(npz["cloudprob"])
    t20 = tuple(float(v) for v in np.asarray(npz["transform_20m"]))
    crs20 = str(npz["crs_20m"])

    clean, clean_any, land_votes = [], [], []
    for i in range(len(slot)):
        if slot[i] != "near" or not fval[i]:
            continue
        # cloudprob 255 = product-unavailable sentinel (spec §2.2 "where
        # available") — the threshold applies only to real 0-100 values
        bad = np.isin(scl[i], SCL_BAD) | ((cp[i] <= 100)
                                          & (cp[i] > cloudprob_max))
        wet = np.isin(scl[i], SCL_WATER_SNOW)
        clean.append(_mask20_to_cond(~bad & ~wet, t20, crs20, bbox, crs))
        clean_any.append(_mask20_to_cond(~bad, t20, crs20, bbox, crs))
        land_votes.append(_mask20_to_cond(~wet, t20, crs20, bbox, crs))
    if not clean:
        z = np.zeros((0, 128, 128), bool)
        return z, np.zeros((128, 128), bool), z
    land = np.mean(np.stack(land_votes), axis=0) >= 0.5
    return np.stack(clean), land, np.stack(clean_any)


def exposure_anchor(npz: dict, bbox, crs, *, q_lo=0.10, q_hi=0.90, n_q=33,
                    cloudprob_max: int = 30, payload_sha256=None):
    """v3 per-crop exposure anchor from the crop's own s2stack payload.

    Pools SCL-clean burst pixels — water INCLUDED (the fit is per-crop and
    content-local, so matching the crop's own water level is desired; the
    bounded gain protects land), snow/cloud/shadow excluded. Returns the
    per-band mid-body quantiles plus the majority clean mask applied to the
    synthetic side. None when no usable burst frames.
    """
    frames, valid = s2_burst_to_cond(npz, bbox, crs)
    if not frames.shape[0]:
        return None
    _, _, clean_any = burst_masks_cond(npz, bbox, crs,
                                       cloudprob_max=cloudprob_max)
    levels = np.linspace(q_lo, q_hi, n_q)
    px = [[], [], []]
    votes = []
    for fi in range(frames.shape[0]):
        v = valid[fi] & clean_any[fi]
        if v.sum() < 500:
            continue
        votes.append(v)
        for c in range(3):
            px[c].append(frames[fi][c][v])
    if not px[0]:
        return None
    pooled = [np.concatenate(b) for b in px]
    maj = np.mean(np.stack(votes), axis=0) >= 0.5
    return {"real_q": [np.quantile(b.astype(np.float64), levels).tolist()
                       for b in pooled],
            "land": maj,
            "n_clean_px": int(min(len(b) for b in pooled)),
            "payload_sha256": payload_sha256}
