"""
data/slovenia/synthetic_config.py
=================================
Central, extensible configuration for the **synthetic Sentinel-2 LR branch** (schema v5).
See docs/plans/slovenia_synthetic_lr_v5.md for the full rationale.

The synthetic branch builds an LR image *only from the HR aerial orthophoto*, so it is perfectly
co-registered to HR by construction (no temporal/content mismatch, no coreg residual). It is the
pixel-faithful supervision target. The existing real Sentinel-2 branch (`lr_coreg`) is preserved
untouched — it anchors real S2 radiometry/noise/deployment domain but is NOT pixel-aligned supervision.

NOTHING about the synthetic build is hard-coded in the stage scripts — sigma priors, color space,
downsampling, harmonization mode, the noise model and the ablation switches all live here.

Design constants that are deliberately FIXED (not fit on Slovenian data):
  * SEN2NAIP per-band Gaussian sigma (RGB 3.0/2.9/2.9, NIR 3.4) — a physics-informed PRIOR. We do not
    re-fit sigma by minimising DOF↔S2 MAE because DOF and real S2 are temporally/content-misaligned;
    that MAE confounds true sensor blur with content disagreement and would over-blur the LR.
  * Gaussian blur + bilinear ×4 downsample, no extra anti-aliasing beyond the explicit blur (SEN2NAIP
    chain). The blur is applied in LINEAR light (sRGB must be linearised first — DOF is 8-bit display).
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

SYNTH_SCHEMA_VERSION = 5

# ── SEN2NAIP degradation priors (FIXED; see docs) ────────────────────────────
# Per-band Gaussian sigma in HR-pixel units on the 2.5 m grid (the grid that downsamples ×4 → 10 m).
# Order is R, G, B to match the corpus HR band order (hr_* keys are RGB).
# VERIFIED from opensr_degradation/naipd/blur.py: torchvision GaussianBlur(kernel_size=13, sigma=…)
# with (R,G,B,NIR)=(3.0,2.9,2.9,3.4); the paper confirms "best sigma … 3.0, 2.9, 2.9, 3.4". The σ were
# OPTIMISED for kernel_size=13, so we reproduce that kernel (BLUR_TRUNCATE=2.0 → scipy radius ≈ 6).
SEN2NAIP_SIGMA_RGB = (3.0, 2.9, 2.9)     # R, G, B
SEN2NAIP_SIGMA_NIR = 3.4                  # NIR (used only if a DOF050IR NIR HR source is available)
SEN2NAIP_KERNEL = 13                      # torchvision GaussianBlur kernel size (radius 6)
BLUR_TRUNCATE = 2.0                       # scipy truncate that reproduces kernel_size≈13 for σ≈3
SR_FACTOR = 4                             # ×4: 2.5 m HR (512px) → 10 m LR (128px)


@dataclass
class SynthConfig:
    # ── schema / provenance ──
    synth_schema_version: int = SYNTH_SCHEMA_VERSION

    # ── source / target keys in the pair npz (additive; never overwritten) ──
    hr_key: str = "hr_2.5"                # HR @2.5 m, display sRGB [0,1], [3,512,512] (×4 of lr_coreg)
    hr_nir_key: str = "hr_nir_2.5"        # optional HR NIR @2.5 m (only if DOF050IR was fetched)
    real_lr_key: str = "lr_coreg"         # real coregistered S2 RGB reflectance [3,128,128] (PRESERVED)
    real_lr_nir_key: str = "lr_nir_coreg"  # real coregistered S2 NIR reflectance [128,128]
    out_key: str = "lr_synth"             # synthetic LR RGB reflectance [3,128,128] (drop-in for lr_coreg)
    out_nir_key: str = "lr_synth_nir"     # synthetic LR NIR reflectance [128,128]

    # ── degradation: blur ──
    degradation_mode: str = "fixed_sen2naip_sigma"   # | "jittered_sigma" (ablation)
    sigma_rgb: tuple = SEN2NAIP_SIGMA_RGB            # (R, G, B) on the 2.5 m grid
    sigma_nir: float = SEN2NAIP_SIGMA_NIR
    sigma_jitter_frac: float = 0.0                   # jittered_sigma: per-tile U(1-j,1+j) × sigma
    blur_truncate: float = BLUR_TRUNCATE             # =2.0 → scipy radius≈6 ⇒ matches SEN2NAIP kernel_size 13

    # ── degradation: color space ──
    # "srgb"  : exact IEC sRGB inverse transfer (DEFAULT — DOF is 8-bit display sRGB)
    # "g22"   : approximate gamma 2.2 inverse (documented approximation)
    # "linear": input already linear/reflectance (USE FOR SEN2NAIP VALIDATION — NAIP HR is reflectance)
    gamma_mode: str = "srgb"

    # ── degradation: downsample ──
    sr_factor: int = SR_FACTOR
    downsample: str = "bilinear"                      # bilinear, no antialias (Gaussian is the AA filter)

    # ── harmonization (DOF→S2 distribution match) ──
    # "global"          : one corpus-level per-band monotonic quantile map (DEFAULT, robust to misalign)
    # "none"            : leave the degraded LINEAR-light values (debug / ablation)
    # "per_cell_refine" : global ⊕ weak per-tile histogram nudge (EXPERIMENTAL, off by default)
    harmonization_mode: str = "global"
    harmonization_path: str = "data/sat_data/slovenia_corpus/harmonization/dof2s2_global_v1.json"
    per_cell_alpha: float = 0.2                       # per_cell_refine blend weight (0.1–0.3)

    # ── noise / artifacts (conservative; keeps synth LR from being unrealistically clean) ──
    noise_enabled: bool = True
    noise_model: str = "gaussian"                    # additive per-band Gaussian in reflectance units
    # noise_mode selects the model when noise_enabled (data/slovenia/calibrate_noise.py fits the calibrated
    # ones from real lr_coreg). DEFAULT "fixed_gaussian" reproduces the conservative pre-Phase-3 behaviour.
    #   "none"               : no noise (debug / clean ablation)              ⇔ noise_enabled=False
    #   "fixed_gaussian"     : additive per-band Gaussian, noise_sigma_refl   (DEFAULT, conservative)
    #   "calibrated_gaussian": additive per-band Gaussian, residual-matched σ from a noise-calib JSON
    #   "signal_dependent"   : additive σ(pixel)=sqrt(a+b·signal) from the calib JSON (shot+read noise)
    noise_mode: str = "fixed_gaussian"
    noise_calibration_path: str = "data/sat_data/slovenia_corpus/noise/s2_noise_calib_v1.json"
    noise_calibration_version: str | None = None     # set at gen time when a calib JSON is loaded
    # Conservative FIXED defaults (reflectance). Calibrated values are loaded from the calib JSON at
    # gen time (they OVERWRITE these in calibrated_gaussian mode) so this dataclass stays self-describing.
    noise_sigma_refl: tuple = (0.0015, 0.0015, 0.0015)   # (R, G, B)
    noise_sigma_refl_nir: float = 0.0020
    # signal-dependent params (var = a + b·reflectance); populated from the calib JSON when used.
    noise_signal_dep_a: tuple = (0.0, 0.0, 0.0)          # (R, G, B) read-noise variance floor
    noise_signal_dep_b: tuple = (0.0, 0.0, 0.0)          # (R, G, B) shot-noise slope
    noise_signal_dep_a_nir: float = 0.0
    noise_signal_dep_b_nir: float = 0.0
    noise_seed_base: int = 1234                      # per-tile seed = hash(name) ^ base → reproducible

    # ── NIR (DOF050IR) ──
    nir_enabled: bool = False                        # opt-in; build hr_nir sidecars via data.slovenia.dof_nir
    nir_strict: bool = False                         # if True, a cell with no HR NIR is an error (not skip)

    # ── debug / IO behaviour ──
    debug_intermediates: bool = False                # also store lr_synth_unharmonized (+linear-blur)
    overwrite: bool = False                          # re-generate even if out_key already present
    workers: int = 4

    # ── reflectance handling ──
    reflectance_scale: int = 10000                   # S2 DN→reflectance convention (lr_coreg already /10000)

    # —— helpers ——
    def sigma_for(self, band_index: int) -> float:
        """sigma for RGB band index 0/1/2."""
        return float(self.sigma_rgb[band_index])

    def provenance(self) -> dict:
        """Compact dict embedded in meta for reproducibility."""
        d = asdict(self)
        d["sen2naip_sigma_rgb"] = list(SEN2NAIP_SIGMA_RGB)
        d["sen2naip_sigma_nir"] = SEN2NAIP_SIGMA_NIR
        return d
