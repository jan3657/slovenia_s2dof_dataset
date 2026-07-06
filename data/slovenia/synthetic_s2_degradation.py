"""
data/slovenia/synthetic_s2_degradation.py
=========================================
The synthetic Sentinel-2-style degradation chain (schema v5). Pure, deterministic, testable —
no I/O, no corpus knowledge. Given ONE HR aerial tile it produces an S2-like LR tile that is
perfectly co-registered to HR by construction.

Chain (SEN2NAIP-faithful; see docs/plans/slovenia_synthetic_lr_v5.md):

    HR display sRGB [0,1]                         (DOF: 8-bit display imagery, hr_2.5 = [3,512,512])
      → (1) linearise sRGB                        (blur must happen in LINEAR light, not gamma space)
      → (2) per-band Gaussian blur, SEN2NAIP σ    (R 3.0 / G 2.9 / B 2.9 ; NIR 3.4) on the 2.5 m grid
      → (3) bilinear ×4 downsample to 10 m        (no extra anti-aliasing — the blur IS the AA filter)
      → (4) distribution harmonization → S2 refl  (global DOF→S2 per-band monotonic map; optional)
      → (5) S2-calibrated noise                   (conservative additive Gaussian; optional)
      → lr_synth  [3,128,128] reflectance         (drop-in twin of lr_coreg)

Why linearise first: blurring is a physical area-integration of linear radiance. Doing it in gamma
space mis-shapes edge response, and a per-band monotonic harmonization (step 4) is pointwise so it
CANNOT undo that spatial error. Why fixed SEN2NAIP σ and not a DOF↔S2 fit: see the config docstring.

SEN2NAIP validation uses this exact module with gamma_mode="linear" (their HR is already reflectance,
not sRGB), harmonization off, noise off → pure blur+downsample, compared to their published LR.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy.ndimage import gaussian_filter

from data.slovenia.synthetic_config import SynthConfig


# ── (1) sRGB transfer ────────────────────────────────────────────────────────
def srgb_to_linear(x: np.ndarray, mode: str = "srgb") -> np.ndarray:
    """Display-encoded [0,1] → linear light [0,1].
    mode: 'srgb' exact IEC 61966-2-1 inverse · 'g22' approx gamma 2.2 · 'linear' identity (already linear).
    """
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
    raise ValueError(f"unknown gamma mode {mode!r}")


def linear_to_srgb(x: np.ndarray, mode: str = "srgb") -> np.ndarray:
    """Inverse of srgb_to_linear (for round-trip tests / debug previews)."""
    x = np.asarray(x, np.float64)
    if mode == "linear":
        return x.astype(np.float32)
    x = np.clip(x, 0.0, 1.0)
    if mode == "g22":
        return np.power(x, 1.0 / 2.2).astype(np.float32)
    if mode == "srgb":
        a = 0.055
        enc = np.where(x <= 0.0031308, x * 12.92, (1 + a) * np.power(x, 1 / 2.4) - a)
        return enc.astype(np.float32)
    raise ValueError(f"unknown gamma mode {mode!r}")


# ── (2) per-band Gaussian blur ───────────────────────────────────────────────
def gaussian_blur_per_band(img_chw: np.ndarray, sigmas, truncate: float = 4.0) -> np.ndarray:
    """Blur each band of [C,H,W] with its own σ (in HR-pixel units). mode='reflect' at edges."""
    img = np.asarray(img_chw, np.float32)
    if img.ndim != 3:
        raise ValueError(f"expected [C,H,W], got {img.shape}")
    out = np.empty_like(img)
    for c in range(img.shape[0]):
        out[c] = gaussian_filter(img[c], sigma=float(sigmas[c]), mode="reflect", truncate=truncate)
    return out


# ── (3) bilinear ×4 downsample ───────────────────────────────────────────────
def bilinear_downsample(img_chw: np.ndarray, factor: int, method: str = "bilinear") -> np.ndarray:
    """[C,H,W] → [C,H/factor,W/factor] by plain bilinear (no anti-alias — the σ blur is the AA filter).

    Canonical implementation is torch F.interpolate(mode='bilinear', align_corners=False,
    antialias=False) — the same op SEN2NAIP / opensr-degradation use, so the validation is apples-to-
    apples. Falls back to a NumPy align_corners=False bilinear if torch is unavailable.
    """
    img = np.asarray(img_chw, np.float32)
    c, h, w = img.shape
    oh, ow = h // factor, w // factor
    if method != "bilinear":
        raise ValueError(f"unsupported downsample {method!r}")
    try:
        import torch
        import torch.nn.functional as F
        t = torch.from_numpy(img).unsqueeze(0)                       # [1,C,H,W]
        out = F.interpolate(t, size=(oh, ow), mode="bilinear",
                            align_corners=False, antialias=False)
        return out.squeeze(0).numpy().astype(np.float32)
    except Exception:
        return _np_bilinear_downsample(img, oh, ow).astype(np.float32)


def _np_bilinear_downsample(img: np.ndarray, oh: int, ow: int) -> np.ndarray:
    """align_corners=False bilinear resample in pure NumPy (torch-equivalent sampling grid)."""
    c, h, w = img.shape
    ys = (np.arange(oh) + 0.5) * (h / oh) - 0.5
    xs = (np.arange(ow) + 0.5) * (w / ow) - 0.5
    ys = np.clip(ys, 0, h - 1); xs = np.clip(xs, 0, w - 1)
    y0 = np.floor(ys).astype(int); x0 = np.floor(xs).astype(int)
    y1 = np.clip(y0 + 1, 0, h - 1); x1 = np.clip(x0 + 1, 0, w - 1)
    wy = (ys - y0)[:, None]; wx = (xs - x0)[None, :]
    out = np.empty((c, oh, ow), np.float32)
    for ch in range(c):
        a = img[ch]
        top = a[y0][:, x0] * (1 - wx) + a[y0][:, x1] * wx
        bot = a[y1][:, x0] * (1 - wx) + a[y1][:, x1] * wx
        out[ch] = top * (1 - wy) + bot * wy
    return out


# ── (5) noise ────────────────────────────────────────────────────────────────
def add_noise(img_chw: np.ndarray, sigmas, rng: np.random.Generator) -> np.ndarray:
    """Additive per-band Gaussian noise in reflectance units (fixed or calibrated σ); clip at 0."""
    img = np.asarray(img_chw, np.float32)
    noise = np.stack([rng.normal(0.0, float(sigmas[c]), img.shape[1:]) for c in range(img.shape[0])])
    return np.clip(img + noise.astype(np.float32), 0.0, None).astype(np.float32)


def add_noise_signal_dependent(img_chw: np.ndarray, a, b, rng: np.random.Generator) -> np.ndarray:
    """Signal-dependent additive Gaussian: per-pixel σ = sqrt(max(0, a + b·signal)) (shot+read noise).
    a,b are per-band (var floor + shot-noise slope). Reproduces S2's brightness-dependent noise."""
    img = np.asarray(img_chw, np.float32)
    out = np.empty_like(img)
    for c in range(img.shape[0]):
        var = np.clip(float(a[c]) + float(b[c]) * img[c], 0.0, None)
        out[c] = img[c] + rng.normal(0.0, 1.0, img.shape[1:]).astype(np.float32) * np.sqrt(var).astype(np.float32)
    return np.clip(out, 0.0, None).astype(np.float32)


def _apply_noise(harm: np.ndarray, cfg: SynthConfig, kind: str, rng) -> np.ndarray:
    """Route to the configured noise model. Returns float32. No-op if disabled / rng is None."""
    mode = "none" if (not cfg.noise_enabled or rng is None) else cfg.noise_mode
    if mode == "none":
        return harm.astype(np.float32)
    if mode == "signal_dependent":
        if kind == "nir":
            a = [cfg.noise_signal_dep_a_nir] * harm.shape[0]
            b = [cfg.noise_signal_dep_b_nir] * harm.shape[0]
        else:
            a, b = cfg.noise_signal_dep_a, cfg.noise_signal_dep_b
        return add_noise_signal_dependent(harm, a, b, rng)
    # fixed_gaussian | calibrated_gaussian — both additive Gaussian; the calibrated σ are loaded into
    # cfg.noise_sigma_refl by gen_synth_lr (calibrate_noise.py is the source of those numbers).
    nsig = ([cfg.noise_sigma_refl_nir] * harm.shape[0]) if kind == "nir" else cfg.noise_sigma_refl
    return add_noise(harm, nsig, rng)


# ── orchestrate one tile ──────────────────────────────────────────────────────
def _resolve_sigmas(base_sigmas, cfg: SynthConfig, rng: Optional[np.random.Generator]):
    if cfg.degradation_mode == "jittered_sigma" and cfg.sigma_jitter_frac > 0 and rng is not None:
        j = cfg.sigma_jitter_frac
        return [s * float(rng.uniform(1 - j, 1 + j)) for s in base_sigmas]
    return list(base_sigmas)


def degrade(hr_chw: np.ndarray, cfg: SynthConfig, *, harmonizer=None, kind: str = "rgb",
            rng: Optional[np.random.Generator] = None, debug: bool = False) -> dict:
    """Run the chain on ONE HR tile. `kind` = 'rgb' ([3,H,W]) or 'nir' ([1,H,W] or [H,W]).

    Returns {'lr_synth': [...], ...debug intermediates if debug}. Output is float32 reflectance
    (harmonized) or float32 linear-light (if harmonization off).
    """
    img = np.asarray(hr_chw, np.float32)
    squeeze_nir = False
    if kind == "nir" and img.ndim == 2:
        img = img[None]; squeeze_nir = True
    if img.ndim != 3:
        raise ValueError(f"expected [C,H,W] (or [H,W] for nir), got {img.shape}")

    base_sigmas = ([cfg.sigma_nir] * img.shape[0]) if kind == "nir" else list(cfg.sigma_rgb)
    sigmas = _resolve_sigmas(base_sigmas, cfg, rng)

    lin = srgb_to_linear(img, cfg.gamma_mode)                         # (1)
    blur = gaussian_blur_per_band(lin, sigmas, cfg.blur_truncate)     # (2)
    down = bilinear_downsample(blur, cfg.sr_factor, cfg.downsample)   # (3)

    out = {"_sigmas": sigmas}
    if debug:
        out["lr_synth_linblur"] = down.copy()

    if cfg.harmonization_mode == "none" or harmonizer is None:
        harm = down
    else:
        harm = harmonizer.apply(down, kind=kind)                     # (4) → reflectance
    if debug:
        out["lr_synth_unharmonized"] = down.copy()

    result = _apply_noise(harm, cfg, kind, rng)                      # (5) noise-mode aware

    out["lr_synth"] = result[0] if squeeze_nir else result
    return out


def make_rng(name: str, cfg: SynthConfig) -> np.random.Generator:
    """Deterministic per-tile RNG so noise/jitter are reproducible across re-runs.
    Uses a stable hash (blake2b) — Python's builtin hash() is salted per-process (PYTHONHASHSEED)."""
    import hashlib
    h = int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big") % (2 ** 31)
    return np.random.default_rng(h ^ cfg.noise_seed_base)
