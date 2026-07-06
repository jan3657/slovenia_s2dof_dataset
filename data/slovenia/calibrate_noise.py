"""
data/slovenia/calibrate_noise.py  —  real-S2 noise/statistics calibration (schema v5, Phase 3)
==============================================================================================
Estimate a *robust, reproducible, NON-LEARNED* noise model for the synthetic LR branch from the
real Sentinel-2 branch (`lr_coreg`), so `lr_synth` is no longer unrealistically clean. This is
CORPUS-SIDE calibration only — no neural noise model, no learned harmonizer (see the v5 plan).

WHY this (and not just a fixed σ):
  The conservative default adds a fixed σ=0.0015 reflectance per band. Measured against real S2 that
  is ~2× too low: the real `lr_coreg` high-frequency residual floor is ~0.0035 reflectance (visible
  bands), while the synthetic LR *before noise* already carries ~0.0019–0.0025 of HF residual from the
  downsampled HR detail. So the noise we should ADD is the part of the real residual NOT already
  present in synth:  σ_add = sqrt(max(0, σ_real² − σ_synth0²))   (per band, "residual-matched").

ESTIMATORS (both reported; residual-matching uses the Laplacian one):
  * Immerkær Laplacian   — σ ≈ sqrt(π/2)/6 · mean|conv(I, L)|, L the 3×3 Laplacian. Robust to smooth
    structure (the Laplacian annihilates locally-linear signal), so it isolates the additive noise +
    micro-texture floor. This is the canonical fast noise estimator.
  * Flat-patch low-σ     — the p-th percentile of per-window std over 8×8 windows. Upper bound on the
    noise (still contains residual content), reported as a cross-check, NOT used for the additive σ.
  * Signal-dependent fit — var_floor ≈ a + b·μ from the lower envelope of (window mean, window var).
    S2 has a shot-noise term, so b>0 is expected. Optional model; default off.

All estimates aggregate per band as the MEDIAN over a sample of `lr_coreg` tiles (nodata-masked,
percentile-trimmed to drop cloud/shadow tails). Output is a versioned JSON consumed by gen_synth_lr.

    source scripts/_env.sh
    python -m data.slovenia.calibrate_noise --split train --max-pairs 200    # fit + save calibration
    python -m data.slovenia.calibrate_noise --split train --max-pairs 80 --quick
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import json
import logging
from pathlib import Path

import numpy as np
from scipy.ndimage import convolve

from data.slovenia.synthetic_config import SynthConfig
from data.slovenia.synthetic_s2_degradation import degrade
from data.slovenia.harmonize_fit import Harmonizer

log = logging.getLogger("calibrate_noise")
NOISE_CALIB_VERSION = "s2noise_immerkaer_v1"
BANDS = ["R", "G", "B"]
_LAPLACIAN = np.array([[1.0, -2.0, 1.0], [-2.0, 4.0, -2.0], [1.0, -2.0, 1.0]], dtype=np.float64)
_IMM_SCALE = float(np.sqrt(np.pi / 2.0) / 6.0)   # 6 = sqrt(sum(L^2)) for the 3×3 Laplacian


# ── noise estimators (pure, testable) ─────────────────────────────────────────
def immerkaer_sigma(band2d: np.ndarray, mask: np.ndarray | None = None) -> float:
    """Immerkær additive-noise std for one band [H,W] (reflectance units). mask=valid pixels (bool)."""
    b = np.asarray(band2d, np.float64)
    resp = convolve(b, _LAPLACIAN, mode="reflect")
    if mask is not None:
        resp = resp[mask]
    resp = resp[np.isfinite(resp)]
    if resp.size == 0:
        return float("nan")
    return _IMM_SCALE * float(np.mean(np.abs(resp)))


def flatpatch_sigma(band2d: np.ndarray, win: int = 8, pct: float = 5.0) -> float:
    """p-th percentile of per-window std over non-overlapping `win`×`win` windows (upper bound)."""
    b = np.asarray(band2d, np.float32)
    h, w = b.shape
    stds = []
    for y in range(0, h - win + 1, win):
        for x in range(0, w - win + 1, win):
            patch = b[y:y + win, x:x + win]
            if patch.sum() > 0:            # skip all-nodata windows
                stds.append(float(patch.std()))
    if not stds:
        return float("nan")
    return float(np.percentile(stds, pct))


def signal_dependent_pairs(band2d: np.ndarray, win: int = 16) -> tuple[np.ndarray, np.ndarray]:
    """Per-window (mean reflectance, Immerkær NOISE variance) over `win`×`win` windows.

    The window variance would measure CONTENT, not noise — so we use the per-window Immerkær estimate
    (Laplacian kills smooth/linear structure) as the noise-variance proxy, paired with the window mean.
    This lets a clean var≈a+b·μ shot+read-noise fit emerge from the noise floor, not the texture."""
    b = np.asarray(band2d, np.float64)
    h, w = b.shape
    means, noisevar = [], []
    for y in range(0, h - win + 1, win):
        for x in range(0, w - win + 1, win):
            patch = b[y:y + win, x:x + win]
            if patch.sum() > 0:
                s = immerkaer_sigma(patch)
                if np.isfinite(s):
                    means.append(float(patch.mean())); noisevar.append(float(s * s))
    return np.asarray(means, np.float64), np.asarray(noisevar, np.float64)


def fit_signal_dependent(means: np.ndarray, noisevar: np.ndarray, n_bins: int = 10) -> tuple[float, float]:
    """Fit noise var ≈ a + b·μ from per-window (mean, Immerkær-noise-var). Robust: MEDIAN var per
    μ-bin (Immerkær already rejects structure, so no lower-envelope needed), then a non-negative
    least-squares line. Returns (a,b) clamped ≥0; (0,0) if degenerate."""
    means = np.asarray(means, np.float64); noisevar = np.asarray(noisevar, np.float64)
    ok = np.isfinite(means) & np.isfinite(noisevar)
    means, noisevar = means[ok], noisevar[ok]
    if means.size < n_bins * 2:
        return 0.0, 0.0
    edges = np.unique(np.quantile(means, np.linspace(0, 1, n_bins + 1)))
    if edges.size < 3:
        return 0.0, 0.0
    mu, vmed = [], []
    for i in range(edges.size - 1):
        sel = (means >= edges[i]) & (means <= edges[i + 1])
        if sel.sum() >= 4:
            mu.append(float(means[sel].mean())); vmed.append(float(np.median(noisevar[sel])))
    if len(mu) < 2:
        return 0.0, 0.0
    A = np.vstack([np.ones(len(mu)), np.asarray(mu)]).T
    coef, *_ = np.linalg.lstsq(A, np.asarray(vmed), rcond=None)
    return max(float(coef[0]), 0.0), max(float(coef[1]), 0.0)


# ── corpus pooling ─────────────────────────────────────────────────────────────
def _valid_mask(cor_chw: np.ndarray, p_lo: float, p_hi: float) -> np.ndarray:
    """Bool [H,W]: drop nodata (all-zero) + per-band percentile tails (cloud=bright, shadow=dark)."""
    cor = np.asarray(cor_chw, np.float32)
    keep = cor.sum(0) > 0
    for c in range(cor.shape[0]):
        finite = cor[c][keep]
        if finite.size == 0:
            continue
        lo, hi = np.percentile(finite, [p_lo, p_hi])
        keep &= (cor[c] >= lo) & (cor[c] <= hi)
    return keep


def estimate(corpus: Path, cfg: SynthConfig, names, *, max_pairs, p_lo, p_hi,
             fit_signal_dep: bool, harmonizer) -> dict:
    """Per-band noise calibration from real lr_coreg vs synth(no-noise). Returns the calibration dict."""
    cfg0 = dataclasses.replace(cfg, noise_enabled=False, noise_mode="none")   # synth WITHOUT noise
    real = {b: [] for b in range(3)}        # σ_real (immerkaer) per band, per tile
    syn0 = {b: [] for b in range(3)}        # σ_synth0 (immerkaer, noise off) per band, per tile
    flat = {b: [] for b in range(3)}        # flat-patch σ per band, per tile
    sd_a = {b: [] for b in range(3)}; sd_b = {b: [] for b in range(3)}
    pairs_dir = corpus / "pairs"
    n_used = 0
    for name in names:
        if max_pairs and n_used >= max_pairs:
            break
        p = pairs_dir / f"{name}.npz"
        if not p.exists():
            continue
        try:
            z = np.load(p, allow_pickle=True)
            if cfg.real_lr_key not in z.files or cfg.hr_key not in z.files:
                continue
            cor = z[cfg.real_lr_key].astype(np.float32)
            s0 = degrade(z[cfg.hr_key].astype(np.float32), cfg0, harmonizer=harmonizer,
                         kind="rgb")["lr_synth"].astype(np.float32)
        except Exception as e:
            log.warning("  %s: skip (%s)", name, repr(e)[:100]); continue
        if cor.shape != s0.shape:
            continue
        mask = _valid_mask(cor, p_lo, p_hi)
        if mask.sum() < 256:
            continue
        for b in range(3):
            real[b].append(immerkaer_sigma(cor[b], mask))
            syn0[b].append(immerkaer_sigma(s0[b], mask))
            flat[b].append(flatpatch_sigma(cor[b]))
            if fit_signal_dep:
                a, bb = fit_signal_dependent(*signal_dependent_pairs(cor[b]))
                sd_a[b].append(a); sd_b[b].append(bb)
        n_used += 1
    if n_used == 0:
        raise RuntimeError("no usable lr_coreg pairs for noise calibration")

    def med(d, b):
        v = np.asarray(d[b], np.float64); v = v[np.isfinite(v)]
        return float(np.median(v)) if v.size else float("nan")

    sigma_real = [med(real, b) for b in range(3)]
    sigma_synth0 = [med(syn0, b) for b in range(3)]
    sigma_flat = [med(flat, b) for b in range(3)]
    sigma_add = [float(np.sqrt(max(0.0, sr * sr - ss * ss)))
                 for sr, ss in zip(sigma_real, sigma_synth0)]
    calib = {
        "version": NOISE_CALIB_VERSION,
        "estimator": "immerkaer_laplacian",
        "bands": BANDS,
        "n_pairs": int(n_used),
        "split_hint": None,
        "p_trim": [p_lo, p_hi],
        "sigma_real": [round(x, 6) for x in sigma_real],
        "sigma_synth_nonoise": [round(x, 6) for x in sigma_synth0],
        "sigma_add_residual_matched": [round(x, 6) for x in sigma_add],
        "sigma_real_flatpatch": [round(x, 6) for x in sigma_flat],
        "note": ("sigma_add_residual_matched = sqrt(max(0, sigma_real^2 - sigma_synth_nonoise^2)); "
                 "additive per-band Gaussian in S2 reflectance units. Robust (median over tiles), "
                 "nodata-masked + percentile-trimmed. NON-LEARNED, reproducible from this script."),
    }
    if fit_signal_dep:
        calib["signal_dependent"] = {
            "model": "var = a + b * reflectance",
            "a": [round(med(sd_a, b), 8) for b in range(3)],
            "b": [round(med(sd_b, b), 8) for b in range(3)],
            "note": "fit to the lower envelope of (window mean, window var) on real lr_coreg; "
                    "applied as additive sigma(pixel)=sqrt(a + b*signal) in signal_dependent mode "
                    "(matches real S2 noise floor directly; does NOT subtract synth's own residual).",
        }
    return calib


# ── consumption: load a calibration JSON and fold it into a SynthConfig ─────────
def load_calibration(path) -> dict:
    return json.loads(Path(path).read_text())


def apply_to_config(cfg: SynthConfig, calib: dict) -> SynthConfig:
    """Return a cfg copy with calibrated noise σ / (a,b) filled in from a calibration dict.
    Only touches noise fields; everything else (and the chosen noise_mode) is preserved."""
    repl = {}
    add = calib.get("sigma_add_residual_matched")
    if add and len(add) >= 3:
        repl["noise_sigma_refl"] = tuple(float(x) for x in add[:3])
        # NIR: reuse the calibrated NIR σ if present, else the mean RGB additive σ as a proxy.
        repl["noise_sigma_refl_nir"] = float(calib.get("sigma_add_nir", float(np.mean(add[:3]))))
    sd = calib.get("signal_dependent")
    if sd:
        repl["noise_signal_dep_a"] = tuple(float(x) for x in sd.get("a", [0, 0, 0])[:3])
        repl["noise_signal_dep_b"] = tuple(float(x) for x in sd.get("b", [0, 0, 0])[:3])
        repl["noise_signal_dep_a_nir"] = float(np.mean(sd.get("a", [0, 0, 0])[:3]))
        repl["noise_signal_dep_b_nir"] = float(np.mean(sd.get("b", [0, 0, 0])[:3]))
    return dataclasses.replace(cfg, **repl) if repl else cfg


# ── QC: compare the noise modes against real S2 ────────────────────────────────
def compare_noise_modes(corpus: Path, cfg: SynthConfig, names, *, max_pairs, p_lo, p_hi,
                        harmonizer, calib: dict) -> dict:
    """For a sample of tiles, measure the Immerkær residual σ of real lr_coreg vs synth under each
    noise mode (none / fixed_gaussian / calibrated_gaussian / signal_dependent). The mode whose synth
    residual best matches REAL is the most realistic. Returns a QC dict (median σ per band per mode)."""
    from data.slovenia.synthetic_s2_degradation import make_rng
    modes = {
        "none": dataclasses.replace(cfg, noise_enabled=False, noise_mode="none"),
        "fixed_gaussian": dataclasses.replace(cfg, noise_enabled=True, noise_mode="fixed_gaussian"),
        "calibrated_gaussian": apply_to_config(
            dataclasses.replace(cfg, noise_enabled=True, noise_mode="calibrated_gaussian"), calib),
        "signal_dependent": apply_to_config(
            dataclasses.replace(cfg, noise_enabled=True, noise_mode="signal_dependent"), calib),
    }
    real = {b: [] for b in range(3)}
    syn = {m: {b: [] for b in range(3)} for m in modes}
    pairs_dir = corpus / "pairs"
    n = 0
    for name in names:
        if max_pairs and n >= max_pairs:
            break
        p = pairs_dir / f"{name}.npz"
        if not p.exists():
            continue
        z = np.load(p, allow_pickle=True)
        if cfg.hr_key not in z.files or cfg.real_lr_key not in z.files:
            continue
        hr = z[cfg.hr_key].astype(np.float32); cor = z[cfg.real_lr_key].astype(np.float32)
        mask = _valid_mask(cor, p_lo, p_hi)
        if mask.sum() < 256:
            continue
        for b in range(3):
            real[b].append(immerkaer_sigma(cor[b], mask))
        for m, mcfg in modes.items():
            s = degrade(hr, mcfg, harmonizer=harmonizer, kind="rgb", rng=make_rng(name, mcfg))["lr_synth"]
            for b in range(3):
                syn[m][b].append(immerkaer_sigma(s[b], mask))
        n += 1

    def med3(d):
        return [round(float(np.nanmedian(d[b])), 6) for b in range(3)]
    rmed = med3(real)
    out = {"n_pairs": n, "bands": BANDS, "real_sigma": rmed, "by_mode": {}}
    for m in modes:
        smed = med3(syn[m])
        out["by_mode"][m] = {"sigma": smed,
                             "abs_err_vs_real": round(sum(abs(smed[b] - rmed[b]) for b in range(3)), 6)}
    out["best_mode"] = min(out["by_mode"], key=lambda m: out["by_mode"][m]["abs_err_vs_real"])
    return out


# ── CLI ───────────────────────────────────────────────────────────────────────
def _load_names(corpus: Path, split):
    mf = corpus / "manifest.csv"
    if mf.exists():
        rows = [r for r in csv.DictReader(open(mf)) if r.get("quarantine") != "True"]
        if split:
            rows = [r for r in rows if r.get("split") == split]
        return [r["name"] for r in rows]
    return sorted(p.stem for p in (corpus / "pairs").glob("*.npz"))


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = SynthConfig()
    corpus = Path(args.corpus)
    harmonizer = None
    if cfg.harmonization_mode != "none":
        hp = Path(args.harmonization or cfg.harmonization_path)
        if hp.exists():
            harmonizer = Harmonizer.load(hp)
    names = _load_names(corpus, args.split)
    max_pairs = 60 if args.quick else args.max_pairs
    log.info("calibrating S2 noise on up to %d/%d pairs (split=%s)", max_pairs or len(names),
             len(names), args.split)
    calib = estimate(corpus, cfg, names, max_pairs=max_pairs, p_lo=args.p_lo, p_hi=args.p_hi,
                     fit_signal_dep=not args.no_signal_dep, harmonizer=harmonizer)
    calib["split_hint"] = args.split
    out = Path(args.out or (corpus / "noise" / "s2_noise_calib_v1.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.compare:
        cmp_split = args.compare_split or ("val" if args.split == "train" else args.split)
        cmp_names = _load_names(corpus, cmp_split)
        log.info("noise-mode comparison on split=%s (held out from the fit)", cmp_split)
        qc = compare_noise_modes(corpus, cfg, cmp_names, max_pairs=min(60, max_pairs or 60),
                                 p_lo=args.p_lo, p_hi=args.p_hi, harmonizer=harmonizer, calib=calib)
        qc["compare_split"] = cmp_split
        calib["mode_comparison_qc"] = qc
    out.write_text(json.dumps(calib, indent=2))
    print("\n================ real-S2 noise calibration ================")
    print(f"  pairs used        : {calib['n_pairs']}  (split={args.split})")
    for b, bn in enumerate(BANDS):
        print(f"  {bn}: sigma_real={calib['sigma_real'][b]:.5f}  "
              f"synth0={calib['sigma_synth_nonoise'][b]:.5f}  "
              f"ADD(residual-matched)={calib['sigma_add_residual_matched'][b]:.5f}  "
              f"flatpatch={calib['sigma_real_flatpatch'][b]:.5f}")
    if "signal_dependent" in calib:
        print(f"  signal-dependent  : a={calib['signal_dependent']['a']}  b={calib['signal_dependent']['b']}")
    if "mode_comparison_qc" in calib:
        qc = calib["mode_comparison_qc"]
        print(f"\n  noise-mode comparison vs REAL S2 (split={qc['compare_split']}, n={qc['n_pairs']}):")
        print(f"    REAL S2          {qc['real_sigma']}")
        for m, d in qc["by_mode"].items():
            print(f"    {m:18s} {d['sigma']}   |err|={d['abs_err_vs_real']}")
        print(f"    best match → {qc['best_mode']}")
    print(f"\nwrote {out}")
    print("Use it:  python -m data.slovenia.gen_synth_lr --sidecar --noise-mode calibrated_gaussian "
          f"--noise-calibration {out}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default="data/sat_data/slovenia_corpus")
    p.add_argument("--split", default="train", help="calibrate on this split only (default train)")
    p.add_argument("--out", default=None)
    p.add_argument("--harmonization", default=None)
    p.add_argument("--max-pairs", dest="max_pairs", type=int, default=200)
    p.add_argument("--p-lo", dest="p_lo", type=float, default=2.0)
    p.add_argument("--p-hi", dest="p_hi", type=float, default=98.0)
    p.add_argument("--quick", action="store_true", help="fast run on 60 pairs")
    p.add_argument("--compare", action="store_true",
                   help="also QC-compare noise modes vs real S2 on a held-out split (writes into the JSON)")
    p.add_argument("--compare-split", dest="compare_split", default=None,
                   help="split for --compare (default: val if fit on train, else the fit split)")
    p.add_argument("--no-signal-dep", dest="no_signal_dep", action="store_true",
                   help="skip the signal-dependent (a,b) fit")
    a = p.parse_args()
    if a.split == "":
        a.split = None
    main(a)
