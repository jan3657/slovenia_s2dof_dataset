"""lr_synth_v2 — the §4 synthetic-LR degradation chain (dataset_spec_v4).

Fixed processing order (spec §4): (1) source-declared linearisation →
(2) per-band Gaussian blur on the 1 m grid (σ_R 7.5, σ_G 7.25, σ_B 7.25 px,
truncate 2.0 — the validated v1 lineage's physical blur width: v1 used
σ×2.5 = 3.0/2.9/2.9 on the 2.5 m grid with kernel_size 13 ⇒ radius/σ = 2.0)
→ (3) bilinear to the true 10 m S2 UTM sampling grid → (4) the shared
conditioning-grid operator to 128×128 @ 8 m → (5) per-provider monotonic
quantile harmonisation → (6) calibrated additive Gaussian noise.

Everything is pure numpy/scipy/pyproj and deterministic from
(crop_id, VERSION, params, seed): no torch, no threading, float64
accumulation inside the sampler.
"""
from __future__ import annotations

import hashlib
import json

import numpy as np
import scipy
import pyproj
from scipy.ndimage import gaussian_filter

from data.sidecars import cond_grid

VERSION = "lr_synth_v3.0"
SIGMA_RGB = (7.5, 7.25, 7.25)      # R, G, B on the 1 m grid (spec §4)
BLUR_TRUNCATE = 2.0                # preserves the v1 kernel_extent/σ ratio
PAD_PX = 192                       # reflect pad before stage-3 sampling.
# The 10 m S2 grid is axis-aligned in UTM while the crop is axis-aligned in
# its native CRS; grid convergence between the two (worst case ~5°: NZTM far
# from λ0, or a NAIP UTM zone neighbouring the S2 zone) pushes the UTM grid's
# corners up to ~75 m outside the footprint. 128 px of reflect padding keeps
# every 10 m pixel fully supported; padded content only ever reaches 10 m
# pixels > ~35 m outside the footprint, which stage 4 never samples.
GRID10_MARGIN_M = 60.0             # 10 m margin: stage-4 support + 9x9 MTF kernel

# Source-declared colour pipelines (spec §3 "Colour pipeline" controls §4
# stage 1). The frozen export has no machine-readable declaration, so it is
# frozen HERE from the source-registry evidence
# (design/aerial-source-registry data/aerial/sources/registry.yaml): all
# eight products are 8-bit display orthophotos (JPEG-family delivery),
# standard sRGB linearisation declared valid.
COLOUR_PIPELINE = {
    sid: {"transfer": "srgb", "bit_depth": 8,
          "evidence": "aerial-source-registry: 8-bit display product"}
    for sid in ("us_naip", "es_pnoa", "ch_swisstopo", "nl_pdok",
                "de_niedersachsen", "it_fvg", "si_dof", "nz_linz")
}


# ── stage 1: linearisation ───────────────────────────────────────────────────
def srgb_to_linear(x, mode: str = "srgb") -> np.ndarray:
    """Display-encoded [0,1] → linear light [0,1] (IEC 61966-2-1 inverse)."""
    x = np.asarray(x, np.float64)
    if mode == "linear":
        return x.astype(np.float32)
    x = np.clip(x, 0.0, 1.0)
    if mode == "g22":
        return np.power(x, 2.2).astype(np.float32)
    if mode == "srgb":
        a = 0.055
        lin = np.where(x <= 0.04045, x / 12.92, np.power((x + a) / (1 + a), 2.4))
        return lin.astype(np.float32)
    raise ValueError(f"unknown transfer {mode!r}")


# ── stages 2–4 ───────────────────────────────────────────────────────────────
def degrade_stage14(hr_u8, bbox, crs, source_id, *, sigma_rgb=SIGMA_RGB,
                    blur_truncate=BLUR_TRUNCATE, pad_px=PAD_PX,
                    grid10_margin_m=GRID10_MARGIN_M, mtf_kernel=None) -> dict:
    """Linearise → blur → true-10 m-grid → conditioning grid for ONE crop.

    hr_u8: [1024,1024,3] uint8 RGB. bbox: (west, south, east, north) in ``crs``.
    Returns cond_linear float32 [3,128,128] plus the realised grid geometry.
    """
    transfer = COLOUR_PIPELINE[source_id]["transfer"]
    hr = np.asarray(hr_u8)
    if hr.ndim != 3 or hr.shape[2] != 3:
        raise ValueError(f"expected [H,W,3] uint8, got {hr.shape}")
    west, south, east, north = (float(v) for v in bbox)

    chw = hr.astype(np.float32).transpose(2, 0, 1) / 255.0
    lin = srgb_to_linear(chw, transfer)                               # (1)

    blur = np.empty_like(lin)                                          # (2)
    for c in range(3):
        blur[c] = gaussian_filter(lin[c], sigma=float(sigma_rgb[c]),
                                  mode="reflect", truncate=float(blur_truncate))

    pad = int(pad_px)
    padded = np.pad(blur, ((0, 0), (pad, pad), (pad, pad)), mode="reflect")
    t_pad = (1.0, 0.0, west - pad, 0.0, -1.0, north + pad)

    epsg10, t10, shape10 = cond_grid.s2_utm_grid_for_bbox(               # (3)
        bbox, crs, margin_m=float(grid10_margin_m))
    g10, v10 = cond_grid.resample_bilinear(
        padded, t_pad, t10, src_crs=crs, dst_crs=epsg10, dst_shape=shape10)
    if not v10.all():
        raise RuntimeError(f"stage 3 left invalid 10 m pixels ({(~v10).sum()})")

    if mtf_kernel is not None:                                          # (3b)
        # residual-MTF FIR measured from paired real/synth spectra (v3):
        # models the S2 MTF + orthorectification resampling the Gaussian
        # blur alone does not carry. Applied on the native 10 m grid.
        from scipy.ndimage import convolve
        k = np.asarray(mtf_kernel, np.float64)
        g10 = np.stack([convolve(g10[c].astype(np.float64), k,
                                 mode="nearest")
                        for c in range(3)]).astype(np.float32)

    t_cond = cond_grid.conditioning_transform(west, north)               # (4)
    cond, vc = cond_grid.resample_bilinear(
        g10, t10, t_cond, src_crs=epsg10, dst_crs=crs, dst_shape=(128, 128))
    if not vc.all():
        raise RuntimeError(f"stage 4 left invalid conditioning pixels ({(~vc).sum()})")

    return {
        "cond_linear": cond.astype(np.float32),
        "transform_cond": t_cond,
        "grid10": {"epsg": epsg10, "transform": t10, "shape": shape10},
        "transfer": transfer,
    }


# ── stage 5: harmonisation ───────────────────────────────────────────────────
class QuantileMap:
    """Per-band monotonic quantile map, applied as piecewise-linear interp
    (np.interp — clamps outside the fitted range, so the map stays monotone)."""

    def __init__(self, d: dict):
        self.src_q = [np.asarray(q, np.float64) for q in d["src_q"]]
        self.dst_q = [np.asarray(q, np.float64) for q in d["dst_q"]]
        if len(self.src_q) != len(self.dst_q):
            raise ValueError("src_q/dst_q band count mismatch")
        for q in (*self.src_q, *self.dst_q):
            if np.any(np.diff(q) < 0):
                raise ValueError("quantile vectors must be non-decreasing")

    def apply(self, img_chw: np.ndarray) -> np.ndarray:
        img = np.asarray(img_chw)
        out = np.empty(img.shape, np.float32)
        for c in range(img.shape[0]):
            out[c] = np.interp(img[c].astype(np.float64),
                               self.src_q[c], self.dst_q[c]).astype(np.float32)
        return out

    def to_dict(self) -> dict:
        return {"src_q": [q.tolist() for q in self.src_q],
                "dst_q": [q.tolist() for q in self.dst_q]}


# ── stage 5b: per-crop exposure normalization (v3) ───────────────────────────
def fit_exposure_affine(x_chw, anchor, exposure_params):
    """Bounded per-band affine anchoring the crop's radiometric level on its
    OWN clean real S2 burst quantiles (deploy-safe data).

    anchor: {"real_q": [3][K] quantiles at ``levels``, "land": [H,W] bool,
    "n_clean_px": int}. Fit is least-squares over the mid-body quantiles
    only (tails excluded so snow/cloud/roof CONTENT cannot masquerade as
    exposure); gain/offset are clamped so the correction can fix exposure
    but never morph content. Returns (gain [3], offset [3]) or None when
    the anchor has insufficient support.
    """
    ep = exposure_params
    if anchor is None or anchor.get("n_clean_px", 0) < ep["min_clean_px"]:
        return None
    levels = np.linspace(ep["q_lo"], ep["q_hi"], ep["n_q"])
    land = np.asarray(anchor["land"], bool)
    if land.sum() < ep["min_clean_px"]:
        return None
    g_lo, g_hi = ep["gain_bounds"]
    o_lo, o_hi = ep["offset_bounds"]
    gains, offsets = [], []
    for c in range(3):
        sq = np.quantile(np.asarray(x_chw[c], np.float64)[land], levels)
        rq = np.asarray(anchor["real_q"][c], np.float64)
        A = np.stack([sq, np.ones_like(sq)], axis=1)
        (g, o), *_ = np.linalg.lstsq(A, rq, rcond=None)
        gains.append(float(np.clip(g, g_lo, g_hi)))
        offsets.append(float(np.clip(o, o_lo, o_hi)))
    return gains, offsets


def apply_exposure_affine(x_chw, gains, offsets):
    x = np.asarray(x_chw, np.float32)
    out = np.stack([x[c] * np.float32(gains[c]) + np.float32(offsets[c])
                    for c in range(3)])
    return np.clip(out, 0.0, None).astype(np.float32)


# ── stage 6: noise ───────────────────────────────────────────────────────────
def add_noise_correlated(x_cond, a, b, rng: np.random.Generator, *,
                         grid10, t_cond, crs) -> np.ndarray:
    """v2.1 noise (audit fix 2): signal-dependent Gaussian injected as a
    white field on the crop's true 10 m grid and passed through the SAME
    stage-4 operator, so its amplitude AND spatial correlation on the
    conditioning grid match real S2 noise. Per band:
    noise = sqrt(a + b·x) ⊙ w,  w = stage4(N(0,1) on 10 m) / std(w).
    a, b are fitted on real flat-region spatial residuals (lr_harmonize)."""
    x = np.asarray(x_cond, np.float32)
    h10, w10 = grid10["shape"]
    out = np.empty_like(x)
    for c in range(x.shape[0]):
        eps = rng.normal(0.0, 1.0, (int(h10), int(w10))).astype(np.float32)
        w, _ = cond_grid.resample_bilinear(
            eps, grid10["transform"], t_cond, src_crs=grid10["epsg"],
            dst_crs=crs, dst_shape=(x.shape[1], x.shape[2]))
        sd = float(w.std())
        w = w / sd if sd > 0 else w
        sig = np.sqrt(np.clip(float(a[c]) + float(b[c]) * x[c], 0.0, None))
        out[c] = x[c] + sig * w
    return np.clip(out, 0.0, None).astype(np.float32)


def add_noise(img_chw, sigmas, rng: np.random.Generator) -> np.ndarray:
    """Additive per-band Gaussian in reflectance units, clipped at 0."""
    img = np.asarray(img_chw, np.float32)
    noise = np.stack([rng.normal(0.0, float(sigmas[c]), img.shape[1:])
                      for c in range(img.shape[0])]).astype(np.float32)
    return np.clip(img + noise, 0.0, None).astype(np.float32)


def rng_for(crop_id: str, params_hash_: str, seed_base: int) -> np.random.Generator:
    """Deterministic per-crop RNG: blake2b(version:params:crop) ^ seed_base."""
    key = f"{VERSION}:{params_hash_}:{crop_id}".encode()
    h = int.from_bytes(hashlib.blake2b(key, digest_size=8).digest(), "big")
    return np.random.default_rng(h ^ int(seed_base))


# ── parameters ───────────────────────────────────────────────────────────────
def make_params(*, harmonisation_mode: str = "per_provider_quantile",
                harmonisation: dict | None = None,
                noise_mode: str = "correlated_signal_dependent",
                noise_sigma=None, noise_var_a=None, noise_var_b=None,
                mtf_kernel=None, exposure_mode: str = "per_crop_affine",
                seed_base: int = 20260818) -> dict:
    return {
        "version": VERSION,
        "sigma_rgb": list(SIGMA_RGB),
        "blur_truncate": BLUR_TRUNCATE,
        "pad_px": PAD_PX,
        "grid": {"gsd10_m": 10.0, "margin10_m": GRID10_MARGIN_M,
                 "cond_size": 128, "cond_gsd_m": 8.0,
                 "operator_version": cond_grid.GRID_OPERATOR_VERSION,
                 # canonical shared operator (deploy loader), parity-locked by
                 # tests/sidecars/test_cond_grid_parity.py
                 "operator_canonical": {
                     "repo": "semantic_conditioning@ds/loader",
                     "file": "semcond/loader/conditioning_grid.py",
                     "commit": "61d88aaff301931f8abc9153da9350a294c6d3e1",
                     "sha256": "8582a9c0da5fc667e4fb83dd4d9d84ff026ce344"
                               "949ed218a525fe99f5830d9f"}},
        "colour_pipeline": COLOUR_PIPELINE,
        "harmonisation": {"mode": harmonisation_mode,
                          "maps": harmonisation},
        "noise": {"mode": noise_mode,
                  "sigma_refl": None if noise_sigma is None else [float(s) for s in noise_sigma],
                  "var_a": None if noise_var_a is None else [float(v) for v in noise_var_a],
                  "var_b": None if noise_var_b is None else [float(v) for v in noise_var_b],
                  "seed_base": int(seed_base)},
        "mtf": {"mode": "none" if mtf_kernel is None else "residual_fir",
                "kernel": mtf_kernel},
        "exposure": {"mode": exposure_mode, "q_lo": 0.10, "q_hi": 0.90,
                     "n_q": 33, "gain_bounds": [0.6, 1.6],
                     "offset_bounds": [-0.04, 0.04], "min_clean_px": 3000},
        "bands": ["B04", "B03", "B02"],   # lr channel order is R,G,B
        "libs": {"numpy": np.__version__, "scipy": scipy.__version__,
                 "pyproj": pyproj.__version__,
                 "proj": pyproj.proj_version_str},
    }


def params_hash(params: dict) -> str:
    # identical to contract.build_config_hash — ONE hash names a build config
    blob = json.dumps(params, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


# ── full chain ───────────────────────────────────────────────────────────────
def degrade_full(hr_u8, row, params: dict, anchor=None):
    """Run the complete chain for one crop. Returns (lr f32 [3,128,128], meta).

    ``anchor`` (v3): per-crop exposure anchor from the crop's own s2stack
    payload (lr_fidelity.exposure_anchor); None → identity (recorded)."""
    source_id = row["source_id"]
    if source_id not in params["colour_pipeline"]:
        raise KeyError(f"source {source_id!r} has no colour-pipeline declaration")
    bbox = (row["bbox_west"], row["bbox_south"], row["bbox_east"], row["bbox_north"])
    crs = row["crs"]

    st = degrade_stage14(
        hr_u8, bbox, crs, source_id,
        sigma_rgb=params["sigma_rgb"], blur_truncate=params["blur_truncate"],
        pad_px=params["pad_px"], grid10_margin_m=params["grid"]["margin10_m"],
        mtf_kernel=params.get("mtf", {}).get("kernel"))
    x = st["cond_linear"]

    hmode = params["harmonisation"]["mode"]                             # (5)
    if hmode == "per_provider_quantile":
        maps = params["harmonisation"]["maps"]
        if maps is None:
            raise RuntimeError("harmonisation maps not fitted yet (blocked on s2stack)")
        x = QuantileMap(maps["providers"][source_id]).apply(x)
    elif hmode != "none":
        raise ValueError(f"unknown harmonisation mode {hmode!r}")

    exp_meta = {"mode": "none", "gain": None, "offset": None}
    emode = params.get("exposure", {}).get("mode", "none")              # (5b)
    if emode == "per_crop_affine":
        fit = fit_exposure_affine(x, anchor, params["exposure"])
        if fit is not None:
            gains, offsets = fit
            x = apply_exposure_affine(x, gains, offsets)
            exp_meta = {"mode": "s2_anchor", "gain": gains, "offset": offsets}
        else:
            exp_meta = {"mode": "identity_no_anchor", "gain": None,
                        "offset": None}
    elif emode != "none":
        raise ValueError(f"unknown exposure mode {emode!r}")

    phash = params_hash(params)
    nmode = params["noise"]["mode"]                                     # (6)
    seed_base = params["noise"]["seed_base"]
    if nmode == "correlated_signal_dependent":
        rng = rng_for(row["crop_id"], phash, seed_base)
        x = add_noise_correlated(
            x, params["noise"]["var_a"], params["noise"]["var_b"], rng,
            grid10=st["grid10"], t_cond=st["transform_cond"], crs=crs)
    elif nmode == "calibrated_gaussian":
        rng = rng_for(row["crop_id"], phash, seed_base)
        x = add_noise(x, params["noise"]["sigma_refl"], rng)
    elif nmode != "none":
        raise ValueError(f"unknown noise mode {nmode!r}")

    meta = {
        "version": VERSION,
        "crop_id": row["crop_id"],
        "source_id": source_id,
        "params_hash": phash,
        "seed_base": seed_base,
        "transfer": st["transfer"],
        "crs": str(crs),
        "transform_cond": list(st["transform_cond"]),
        "grid10": {"epsg": st["grid10"]["epsg"],
                   "transform": list(st["grid10"]["transform"]),
                   "shape": list(st["grid10"]["shape"])},
        "bands": params["bands"],
        "grid_operator_version": cond_grid.GRID_OPERATOR_VERSION,
        "exposure": exp_meta,
        "s2_anchor_sha256": None if anchor is None else anchor.get("payload_sha256"),
    }
    return x.astype(np.float32), meta
