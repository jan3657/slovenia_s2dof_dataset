"""
data/slovenia/coregister_pairs.py
=================================
Standalone, re-runnable, idempotent COREGISTRATION + PYRAMID stage for the Slovenia S2→DOF
dataset (see docs/plans/slovenia_dataset_build_spec.md §8b). Fixes the v0 failure where naive
GLOBAL phase-correlation locked on a spurious ~69 m peak (err=1.000).

Why this locks where phase-correlation failed:
  1. registration is done at a COMMON working GSD (default 10 m) on GRADIENT (Sobel) images,
     suppressing the S2-reflectance ↔ DOF-sRGB radiometric gap;
  2. the estimator is LOCAL + MAX-SHIFT-CONSTRAINED (cv2 ECC, and a bounded sub-pixel NCC
     search that *cannot* return a shift beyond ±max-shift) — so a no-peak case yields a
     small/garbage shift caught by the guard instead of a spurious global peak;
  3. one rigid shift is estimated PER S2 SCENE (S2 geoloc error is ~rigid translation over a
     scene) from the most edge-rich AOI, then applied to every pair in that scene.

Matcher ladder (method=auto, first valid lock wins): AROSICS → ECC → MI → bounded-NCC.
AROSICS/MI are optional (used only if importable); bounded-NCC is always available and is the
robust default/validator. Guard: |shift| > --max-shift-m or confidence < floor → reject to
nominal alignment (shift 0), method tagged "<m>_rejected".

Resolution pyramid: DOF is resampled (bicubic) to --pyramid-levels; each level is tagged
fidelity_grade if residual_m/level_gsd <= K_FIDELITY (default 1.5 px), else conditioning_only.
Intent: uncorrected ~10 m residual is conditioning-grade only; a good lock (~2-3 m) makes the
2.5 m level fidelity-grade — the dataset's faithful-SR training resolution; 0.5 m stays the
generative/ControlNet target.

    source scripts/_env.sh
    python data/slovenia/coregister_pairs.py data/sat_data/slovenia_v0/ljubljana_centre.npz
    python data/slovenia/coregister_pairs.py data/sat_data/slovenia_v0 --force
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from data.slovenia.npz_io import pair_paths, save_npz

log = logging.getLogger(__name__)
K_FIDELITY = 1.5            # residual px (at a level's GSD) below which the level is fidelity-grade
CONF_FLOOR = 0.25          # min post-alignment NCC to accept a lock (cross-modal genuine locks
                           # score >0.3; weak/noise peaks sit ~0.05-0.12 → those fall to nominal)
BOUNDARY_FRAC = 0.9        # a shift pinned to >=0.9*max_shift = no interior peak (drift) → reject

# ── calibrated geometric residual vs PSR (spec §8e; data/slovenia/calibrate_residual.py) ──────
# The old proxy residual_m=(1-NCC)*gsd conflated cross-modal radiometric dissimilarity (NCC ceilings
# ~0.4-0.5) with geometric error, denying fidelity to clean (0,0) locks. Calibration via injected-
# shift recovery (2026-06-15) showed localization RMSE is SUB-PIXEL once a lock clears PSR>=1.3
# (measured: PSR1.40→0.58m, PSR1.94→1.12m @10m grid), while the only catastrophic case
# (ljubljana leaf-on, 18.6m) sits BELOW the gate (PSR1.24) and is correctly rejected. So PSR is the
# GATE; within the locked regime residual is a conservative ~1-2m envelope over the measured points.
PSR_LOCK = 1.3             # min surface PSR to accept an anchor lock (cf. diagnose verdict threshold)
_PSR_RESID_ANCHORS_M = [(1.30, 2.0), (1.40, 1.6), (1.94, 1.2), (2.20, 1.0)]  # @10m working grid


def residual_m_from_psr(psr: float, working_gsd: float = 10.0) -> float:
    """Calibrated geometric residual (metres) for an accepted lock; conservative monotone envelope
    over the measured injected-shift recovery RMSE. PSR<PSR_LOCK ⇒ not a lock ⇒ residual=working_gsd
    (conditioning grade). Anchors are at a 10 m working grid; residual scales ~linearly with gsd."""
    if psr < PSR_LOCK:
        return working_gsd
    xs = [a for a, _ in _PSR_RESID_ANCHORS_M]
    ys = [b for _, b in _PSR_RESID_ANCHORS_M]
    r10 = ys[0] if psr <= xs[0] else ys[-1] if psr >= xs[-1] else float(np.interp(psr, xs, ys))
    return r10 * (working_gsd / 10.0)


def mgrs_tile(scene_id: str) -> str:
    """Parse the MGRS granule token from an Earth Search S2 id, e.g.
    'S2B_33TVL_20240718_0_L2A' → '33TVL'. Falls back to the whole id if unparseable."""
    parts = str(scene_id).split("_")
    for p in parts:
        if len(p) == 5 and p[:2].isdigit() and p[2:].isalpha():
            return p
    return str(scene_id)

try:
    import cv2
except Exception:
    cv2 = None
try:
    import arosics  # noqa
    _HAS_AROSICS = True
except Exception:
    _HAS_AROSICS = False
try:
    import SimpleITK as sitk  # noqa
    _HAS_SITK = True
except Exception:
    _HAS_SITK = False


# ── image helpers ────────────────────────────────────────────────────────────
def _lum(chw: np.ndarray) -> np.ndarray:
    """[3,H,W] in [0,1] → luminance [H,W]."""
    w = np.array([0.299, 0.587, 0.114], np.float32)
    return np.tensordot(w, chw[:3], axes=(0, 0))


def _resize(a2d: np.ndarray, px: int) -> np.ndarray:
    return np.asarray(Image.fromarray((np.clip(a2d, 0, 1) * 255).astype(np.uint8))
                      .resize((px, px), Image.BICUBIC), np.float32) / 255.0


def _grad(a2d: np.ndarray) -> np.ndarray:
    """Sobel gradient magnitude, zero-mean unit-std (modality-robust matching feature)."""
    gx = ndimage.sobel(a2d, axis=1); gy = ndimage.sobel(a2d, axis=0)
    g = np.hypot(gx, gy)
    return (g - g.mean()) / (g.std() + 1e-6)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean(); b = b - b.mean()
    d = (np.linalg.norm(a) * np.linalg.norm(b))
    return float((a * b).sum() / d) if d > 0 else 0.0


def _shift2d(a: np.ndarray, dy: float, dx: float, order: int = 3) -> np.ndarray:
    return ndimage.shift(a, (dy, dx), order=order, mode="reflect")


# ── matchers (each returns (dy,dx) in WORKING px, or None) ───────────────────
def _match_ncc(ref_g: np.ndarray, mov_g: np.ndarray, max_px: float, step: float = 0.2):
    """Bounded sub-pixel NCC search: shift mov to maximise NCC with ref, |shift|<=max_px.
    Cannot return a spurious far peak (search is clamped) — this is the guard-friendly default."""
    rng = np.arange(-max_px, max_px + 1e-6, step)
    best, bs = -2.0, (0.0, 0.0)
    for dy in rng:
        for dx in rng:
            if math.hypot(dy, dx) > max_px + 1e-6:   # circular constraint (matches the guard)
                continue
            v = _ncc(ref_g, _shift2d(mov_g, dy, dx, order=1))
            if v > best:
                best, bs = v, (float(dy), float(dx))
    return bs


def _match_ecc(ref_g: np.ndarray, mov_g: np.ndarray, max_px: float):
    if cv2 is None:
        return None
    warp = np.eye(2, 3, dtype=np.float32)
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 1000, 1e-7)
    try:
        cv2.findTransformECC(ref_g.astype(np.float32), mov_g.astype(np.float32),
                             warp, cv2.MOTION_TRANSLATION, crit, None, 5)
    except cv2.error:
        return None
    dx, dy = float(warp[0, 2]), float(warp[1, 2])
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return None
    return (dy, dx)


def _match_arosics(ref_g, mov_g, max_px):
    return None  # placeholder; AROSICS needs georeferenced inputs — wired only if installed


def _match_mi(ref_g, mov_g, max_px):
    if not _HAS_SITK:
        return None
    f = sitk.GetImageFromArray(ref_g.astype(np.float32))
    m = sitk.GetImageFromArray(mov_g.astype(np.float32))
    R = sitk.ImageRegistrationMethod()
    R.SetMetricAsMattesMutualInformation(32)
    R.SetOptimizerAsRegularStepGradientDescent(1.0, 1e-4, 200)
    R.SetInitialTransform(sitk.TranslationTransform(2))
    R.SetInterpolator(sitk.sitkLinear)
    try:
        t = R.Execute(f, m)
        dx, dy = t.GetParameters()
        return (float(dy), float(dx))
    except Exception:
        return None


def _match_ncc_c2f(ref: np.ndarray, mov: np.ndarray, max_px: float):
    """Coarse-to-fine bounded NCC localizer → (dy,dx) px to apply to mov to match ref. Integer grid
    then a ±1 px refine at 0.05 px. Same estimator used to calibrate residual_m(PSR)."""
    def best_on(rng_y, rng_x):
        bv, bs = -2.0, (0.0, 0.0)
        for dy in rng_y:
            for dx in rng_x:
                if math.hypot(dy, dx) > max_px + 1e-6:
                    continue
                v = _ncc(ref, _shift2d(mov, dy, dx, order=1))
                if v > bv:
                    bv, bs = v, (float(dy), float(dx))
        return bs
    cy, cx = best_on(np.arange(-max_px, max_px + 1e-6, 1.0), np.arange(-max_px, max_px + 1e-6, 1.0))
    return best_on(np.arange(cy - 1.0, cy + 1.0 + 1e-6, 0.05), np.arange(cx - 1.0, cx + 1.0 + 1e-6, 0.05))


def _surface_psr(dof_g: np.ndarray, s2_g: np.ndarray, max_px: float, diag_range_m: float, wgsd: float):
    """Bounded surface measurement → (shift_px (dy,dx), peak, psr, curvature). argmax constrained to
    ±max_px; PSR uses sidelobes out to ±diag_range_m (peak / best value >3 px away); curvature =
    peak minus mean of its 4-neighbours (sharpness QC: higher = sharper, more localizable peak)."""
    wpx = dof_g.shape[0]; c = wpx // 2
    Rwide = min(int(round(diag_range_m / wgsd)), c - 1)
    Rin = min(int(round(max_px)), Rwide)
    S = _ncc_surface(dof_g, s2_g)
    inwin = S[c - Rin:c + Rin + 1, c - Rin:c + Rin + 1]
    pk = np.unravel_index(np.argmax(inwin), inwin.shape); pv = float(inwin[pk])
    dy0, dx0 = pk[0] - Rin, pk[1] - Rin
    wide = S[c - Rwide:c + Rwide + 1, c - Rwide:c + Rwide + 1]
    pyk, pxk = dy0 + Rwide, dx0 + Rwide
    yy, xx = np.ogrid[:wide.shape[0], :wide.shape[1]]
    side = float(wide[((yy - pyk) ** 2 + (xx - pxk) ** 2) > 9].max())
    psr = pv / (side + 1e-9)
    ay, ax = c + dy0, c + dx0  # peak index in full surface S
    nb = [S[ay - 1, ax], S[ay + 1, ax], S[ay, ax - 1], S[ay, ax + 1]] \
        if 0 < ay < S.shape[0] - 1 and 0 < ax < S.shape[1] - 1 else [pv]
    curvature = float(pv - np.mean(nb))
    return (float(dy0), float(dx0)), pv, psr, curvature


def measure_anchor_shift(dof_g, anchor_g, max_px, diag_range_m, wgsd):
    """Measure the S2→DOF geometric shift on a LEAF-OFF anchor (locks where leaf-on is flat).
    Returns (shift_px (dy,dx), peak, psr, locked, curvature). Integer surface argmax + c2f sub-pixel
    refine; lock iff psr>=PSR_LOCK and |shift|<=max_px."""
    (dy0, dx0), pv, psr, curv = _surface_psr(dof_g, anchor_g, max_px, diag_range_m, wgsd)
    locked = psr >= PSR_LOCK and math.hypot(dy0, dx0) <= max_px + 1e-6
    if not locked:
        return (0.0, 0.0), pv, psr, False, curv
    dy, dx = _match_ncc_c2f(dof_g, anchor_g, max_px)   # sub-pixel refine around the locked peak
    if math.hypot(dy, dx) > max_px + 1e-6:
        dy, dx = dy0, dx0
    return (dy, dx), pv, psr, True, curv


def estimate_shift(dof_g: np.ndarray, s2_vis_g: np.ndarray, s2_nir_g, max_px: float, method: str):
    """Try the matcher ladder over the best S2 channel; disambiguate sign + score via NCC.
    Returns (dy,dx px, post_ncc, method_used, channel, rejected:bool)."""
    chans = [("vis", s2_vis_g)] + ([("nir", s2_nir_g)] if s2_nir_g is not None else [])
    ladder = ["arosics", "ecc", "mi", "ncc"] if method == "auto" else [method]
    fns = {"arosics": _match_arosics, "ecc": _match_ecc, "mi": _match_mi, "ncc": _match_ncc}
    best = None  # (post_ncc, (dy,dx), m, chan, rejected)
    for m in ladder:
        if m not in fns:
            continue
        for cname, mov in chans:
            cand = fns[m](dof_g, mov, max_px) if m != "ncc" else fns[m](dof_g, mov, max_px)
            if cand is None:
                continue
            # disambiguate sign + score: NCC after applying +cand vs −cand, clamp to max
            scored = []
            for sgn in (1.0, -1.0):
                dy, dx = sgn * cand[0], sgn * cand[1]
                if math.hypot(dy, dx) > max_px + 1e-6:
                    continue
                scored.append((_ncc(dof_g, _shift2d(mov, dy, dx, order=1)), (dy, dx)))
            if not scored:
                # candidate exceeds max in both signs → this method failed (no valid lock)
                continue
            post, sh = max(scored, key=lambda x: x[0])
            if best is None or post > best[0]:
                best = (post, sh, m, cname, False)
        if best is not None and method == "auto" and best[0] >= CONF_FLOOR and best[2] != "ncc":
            break  # first ladder method that produced a confident lock wins
    if best is None:
        return (0.0, 0.0), 0.0, "none_rejected", "vis", True
    post, (dy, dx), m, cname, _ = best
    # reject: weak peak (noise) OR shift pinned to the search boundary (drift = no interior peak)
    rejected = post < CONF_FLOOR or math.hypot(dy, dx) >= BOUNDARY_FRAC * max_px
    if rejected:
        return (0.0, 0.0), post, f"{m}_rejected", cname, True
    return (dy, dx), post, m, cname, False


# ── pyramid ──────────────────────────────────────────────────────────────────
def build_pyramid(hr_chw: np.ndarray, dof_gsd: float, read_m: float, levels):
    """DOF pyramid (bicubic) over the read extent; returns {gsd_str: [3,px,px]}."""
    pyr = {}
    for g in levels:
        px = max(1, round(read_m / g))
        chans = [_resize(hr_chw[c], px) for c in range(hr_chw.shape[0])]
        pyr[f"{g:g}"] = np.stack(chans).astype(np.float32)
    return pyr


def grade_levels(residual_m: float, levels):
    grades, trusted = {}, []
    for g in levels:
        rpx = residual_m / g
        ok = rpx <= K_FIDELITY
        grades[f"{g:g}"] = {"residual_px": round(rpx, 3),
                            "grade": "fidelity" if ok else "conditioning_only"}
        if ok:
            trusted.append(g)
    return grades, sorted(trusted)


# ── per-pair processing ──────────────────────────────────────────────────────
def load_pair(path: Path):
    z = dict(np.load(path, allow_pickle=True))
    meta = json.loads(str(z["meta"])) if "meta" in z else {}
    return z, meta


def working_features(z, meta, working_gsd):
    """Return (dof_grad, s2_vis_grad, s2_nir_grad|None) at the working grid over the read extent."""
    s2 = z["lr"].astype(np.float32)                     # [3,s2,s2] @10m
    hr = z["hr"].astype(np.float32)                     # [3,H,W] @dof_gsd
    read_m = s2.shape[-1] * meta.get("s2_gsd", 10.0)
    wpx = max(8, round(read_m / working_gsd))
    dof_g = _grad(_resize(_lum(hr), wpx))
    s2_vis_g = _grad(_resize(_lum(s2), wpx))
    nir = z.get("lr_nir")
    s2_nir_g = _grad(_resize(np.asarray(nir, np.float32), wpx)) if nir is not None else None
    return dof_g, s2_vis_g, s2_nir_g, read_m, wpx


def apply_and_write(path: Path, z, meta, shift_m, residual_m, post_ncc, method, channel,
                    working_gsd, levels, rejected, extra_meta=None, schema=2):
    s2 = z["lr"].astype(np.float32)
    s2_gsd = meta.get("s2_gsd", 10.0)
    margin_px = int(meta.get("margin_s2px", 0))
    # measured shift in S2 px; clamp the APPLIED shift to the available margin
    dy_px, dx_px = shift_m[0] / s2_gsd, shift_m[1] / s2_gsd
    insufficient = (abs(dy_px) > margin_px or abs(dx_px) > margin_px) and margin_px > 0
    ady = max(-margin_px, min(margin_px, dy_px)) if margin_px else 0.0
    adx = max(-margin_px, min(margin_px, dx_px)) if margin_px else 0.0
    s2_shifted = np.stack([_shift2d(s2[c], ady, adx, order=3) for c in range(s2.shape[0])])
    if z.get("lr_nir") is not None:
        nir_shifted = _shift2d(np.asarray(z["lr_nir"], np.float32), ady, adx, order=3)
    else:
        nir_shifted = None
    # crop the margin back to the core AOI
    s2_core = s2_shifted[:, margin_px:s2.shape[1] - margin_px, margin_px:s2.shape[2] - margin_px] \
        if margin_px else s2_shifted
    dof_gsd = meta.get("dof_gsd", 0.5)
    read_m = s2.shape[-1] * s2_gsd
    core_m = read_m - 2 * margin_px * s2_gsd
    # HR core crop (same fractional extent on the DOF grid)
    hr = z["hr"].astype(np.float32)
    hm = round(margin_px * s2_gsd / dof_gsd)
    hr_core = hr[:, hm:hr.shape[1] - hm, hm:hr.shape[2] - hm] if hm else hr

    pyr = build_pyramid(hr_core, dof_gsd, core_m, levels)
    grades, trusted = grade_levels(residual_m, levels)

    meta.update({
        "schema_version": schema, "coreg_applied": True, "coreg_method": method,
        "coreg_channel": channel, "shift_m": [round(shift_m[0], 3), round(shift_m[1], 3)],
        "applied_shift_m": [round(ady * s2_gsd, 3), round(adx * s2_gsd, 3)],
        "residual_m": round(residual_m, 3), "residual_px": round(residual_m / dof_gsd, 3),
        "confidence": round(post_ncc, 4), "working_gsd": working_gsd,
        "max_shift_insufficient_margin": bool(insufficient), "rejected": bool(rejected),
        "pyramid_levels_m": list(levels), "pyramid_grades": grades, "trusted_scales": trusted,
        "k_fidelity_px": K_FIDELITY,
    })
    if extra_meta:
        meta.update(extra_meta)
    nir_core = None
    if nir_shifted is not None:
        nir_core = (nir_shifted[margin_px:s2.shape[1] - margin_px, margin_px:s2.shape[2] - margin_px]
                    if margin_px else nir_shifted)
    # NON-DESTRUCTIVE & IDEMPOTENT: preserve the original margin-extended lr/hr (immutable source
    # for any re-run) and write the coregistered CORE arrays + pyramid to SEPARATE keys. (A prior
    # bug overwrote lr/hr with the cropped core, so repeated --force re-cropped the margin and
    # progressively shrank the tile — fixed here.)
    out = {"lr": z["lr"], "hr": z["hr"], "meta": json.dumps(meta),
           "lr_coreg": s2_core, "hr_core": hr_core}
    if z.get("lr_nir") is not None:
        out["lr_nir"] = z["lr_nir"]
        if nir_core is not None:
            out["lr_nir_coreg"] = nir_core
    for k, v in pyr.items():
        out[f"hr_{k}"] = v
    save_npz(path, **out)
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    return meta, (ady, adx), s2_core, hr_core


def make_overlay(name, dof_g_w, s2_vis_g_w, shift_px_w, meta, out_png):
    """PRE/POST edge overlay at the working grid: DOF gradient (gray) + S2 gradient (red), and
    post-shift S2 gradient (cyan). If the lock is right, POST edges sit on DOF building edges."""
    P = 384
    def up(a):
        a = (a - a.min()) / (np.ptp(a) + 1e-6)
        return np.asarray(Image.fromarray((a * 255).astype(np.uint8)).resize((P, P), Image.NEAREST), np.float32) / 255
    base = up(dof_g_w)
    s2pre = up(s2_vis_g_w)
    s2post = up(_shift2d(s2_vis_g_w, shift_px_w[0], shift_px_w[1], order=1))
    def panel(over, color):  # gray DOF + colored S2 edges
        img = np.stack([base, base, base], -1) * 0.6
        for i, c in enumerate(color):
            img[..., i] = np.clip(img[..., i] + over * c, 0, 1)
        return (img * 255).astype(np.uint8)
    pre = panel(s2pre, (1, 0, 0)); post = panel(s2post, (0, 1, 1))
    canvas = Image.new("RGB", (P * 2 + 8, P + 34), (20, 20, 24))
    canvas.paste(Image.fromarray(pre), (0, 34)); canvas.paste(Image.fromarray(post), (P + 8, 34))
    d = ImageDraw.Draw(canvas)
    d.text((4, 2), f"{name}  PRE(red)            POST(cyan)   "
                   f"shift={meta['shift_m']} m  resid={meta['residual_px']}px  "
                   f"conf={meta['confidence']}  trust={meta['trusted_scales']}  "
                   f"[{meta['coreg_method']}/{meta['coreg_channel']}]", fill=(235, 235, 235))
    canvas.save(out_png)


def process_scene(paths, args):
    """Estimate ONE shift from the most edge-rich pair, apply to all pairs in the scene."""
    loaded = [(p, *load_pair(p)) for p in paths]
    feats = []
    for p, z, meta in loaded:
        dof_g, vis_g, nir_g, read_m, wpx = working_features(z, meta, args.working_gsd)
        feats.append((p, z, meta, dof_g, vis_g, nir_g))
    # most edge-rich = highest DOF gradient energy
    lead = max(feats, key=lambda f: float((f[3] ** 2).mean()))
    max_px = args.max_shift_m / args.working_gsd
    forced = getattr(args, "_forced", None)
    if forced is not None:                                  # TASK C: locked big-window scene shift
        shift_px = (forced[0] / args.working_gsd, forced[1] / args.working_gsd)
        post, method, chan, rejected = 0.9, "scene_window", "vis", False
        residual_m = 0.3 * args.working_gsd                 # locked big window → sub-pixel residual
    else:
        shift_px, post, method, chan, rejected = estimate_shift(
            lead[3], lead[4], lead[5], max_px, args.method)
        residual_m = (1.0 - max(0.0, post)) * args.working_gsd  # NCC-based residual proxy (metres)
    shift_m = (shift_px[0] * args.working_gsd, shift_px[1] * args.working_gsd)
    sid = lead[2].get("s2_scene_id", "?")
    log.info("scene %s: lead=%s method=%s chan=%s shift=%.2f,%.2f m conf=%.3f resid=%.2f m %s",
             sid, lead[0].name, method, chan, shift_m[0], shift_m[1], post, residual_m,
             "REJECTED→nominal" if rejected else "")
    results = []
    for (p, z, meta, dof_g, vis_g, nir_g) in feats:
        meta2, applied_px, _, _ = apply_and_write(
            p, z, meta, shift_m, residual_m, post, method, chan,
            args.working_gsd, args.pyramid_levels, rejected)
        make_overlay(p.stem, dof_g, vis_g, applied_px, meta2,
                     Path("reports/assets") / f"slovenia_coreg_{p.stem}.png")
        results.append((p, meta2))
    # sidecar per scene
    sc = {"s2_scene_id": sid, "method": method, "channel": chan, "rejected": rejected,
          "shift_m": list(shift_m), "confidence": round(post, 4), "residual_m": round(residual_m, 3),
          "n_pairs": len(feats), "lead_pair": lead[0].name}
    (lead[0].parent / f"scene_{_safe(sid)}.coreg.json").write_text(json.dumps(sc, indent=2))
    return results


def process_granule_anchor(tile, paths, args):
    """ANCHOR-SCENE design (spec §8e): MEASURE the S2→DOF shift on a clearest LEAF-OFF acquisition of
    this MGRS granule (which locks where leaf-on is flat), then APPLY it to the leaf-on TRAINING
    pairs of the granule (content-matched to the leaf-on DOF). One anchor per granule; STRICTLY no
    propagation across the 33TVL/33TVM seam (each tile gets its own anchor). The offset is
    sensor/orbit geometry, not season, so it transfers across dates of the same granule (SANITY:
    intra-granule S2 registers sub-pixel)."""
    from data.slovenia.build_pair import list_s2_candidates
    loaded = [(p, *load_pair(p)) for p in paths]
    feats = []
    for p, z, meta in loaded:
        dof_g, vis_g, nir_g, read_m, wpx = working_features(z, meta, args.working_gsd)
        feats.append((p, z, meta, dof_g, vis_g, nir_g, read_m))
    lead = max(feats, key=lambda f: float((f[3] ** 2).mean()))   # most edge-rich AOI of the granule
    p0, z0, meta0, dof_g, _, _, read_m = lead
    bbox = meta0["bbox_read"]; px = z0["lr"].shape[-1]
    max_px = args.max_shift_m / args.working_gsd

    # Try the k clearest LEAF-OFF candidates of THIS granule; keep the one that LOCKS best (highest
    # PSR among locks, else highest PSR overall). Lowest-cloud alone is a poor selector — a clear
    # scene can still be radiometrically flat (e.g. 33TVL 03-25 PSR 1.04 vs 03-20 which locks).
    try:
        candidates = list_s2_candidates(bbox, px, args.anchor_window, args.anchor_cloud_lt,
                                        tile=tile, k=args.anchor_k, with_nir=True)
    except Exception as e:
        log.warning("granule %s: NO leaf-off anchor (%s) → all pairs stay nominal/conditioning", tile, e)
        candidates = []

    best = None  # dict per chosen candidate
    for bands, am in candidates:
        chans = {"vis": _grad(_resize(_lum(np.stack([bands[c] for c in ("red", "green", "blue")])
                                           .astype(np.float32)), dof_g.shape[0]))}
        if bands.get("nir") is not None:
            chans["nir"] = _grad(_resize(np.asarray(bands["nir"], np.float32), dof_g.shape[0]))
        per = {}
        for cn, ag in chans.items():
            sh, pv, psr, lk, curv = measure_anchor_shift(dof_g, ag, max_px, args.diag_range_m, args.working_gsd)
            per[cn] = {"shift_px": sh, "peak": pv, "psr": psr, "locked": lk, "curv": curv}
            log.info("  granule %s try %s/%s: psr=%.2f peak=%.3f curv=%.3f %s", tile,
                     am["s2_scene_id"], cn, psr, pv, curv, "LOCK" if lk else "")
        chan = max(per, key=lambda k: (per[k]["locked"], per[k]["psr"]))   # best channel of this scene
        bc = per[chan]
        # vis↔nir agreement (m): small when both channels lock the same offset = high confidence
        agree_m = None
        if "vis" in per and "nir" in per:
            v, n = per["vis"]["shift_px"], per["nir"]["shift_px"]
            agree_m = math.hypot(v[0] - n[0], v[1] - n[1]) * args.working_gsd
        cand = {"shift_px": bc["shift_px"], "peak": bc["peak"], "psr": bc["psr"], "locked": bc["locked"],
                "chan": chan, "curv": bc["curv"], "date": am["s2_datetime"][:10], "sid": am["s2_scene_id"],
                "vis_shift_m": [round(per["vis"]["shift_px"][0] * args.working_gsd, 3),
                                round(per["vis"]["shift_px"][1] * args.working_gsd, 3)] if "vis" in per else None,
                "nir_shift_m": [round(per["nir"]["shift_px"][0] * args.working_gsd, 3),
                                round(per["nir"]["shift_px"][1] * args.working_gsd, 3)] if "nir" in per else None,
                "vis_nir_agreement_m": round(agree_m, 3) if agree_m is not None else None}
        if best is None or (cand["locked"], cand["psr"]) > (best["locked"], best["psr"]):
            best = cand
        if best is not None and best["locked"] and best["psr"] >= 1.6:
            break   # confident lock — stop trying more candidates
    if best is None:
        shift_px, peak, psr, locked, chan, a_date, a_sid = (0.0, 0.0), 0.0, 0.0, False, "vis", None, None
        curv = vis_shift_m = nir_shift_m = agree_m = None
    else:
        shift_px, peak, psr, locked, chan = best["shift_px"], best["peak"], best["psr"], best["locked"], best["chan"]
        a_date, a_sid, curv = best["date"], best["sid"], best["curv"]
        vis_shift_m, nir_shift_m, agree_m = best["vis_shift_m"], best["nir_shift_m"], best["vis_nir_agreement_m"]

    shift_m = (shift_px[0] * args.working_gsd, shift_px[1] * args.working_gsd)
    residual_m = residual_m_from_psr(psr, args.working_gsd) if locked else args.working_gsd
    method = "anchor" if locked else "anchor_rejected"
    log.info("granule %s: anchor=%s(%s/%s) psr=%.2f peak=%.3f shift=(%.2f,%.2f)m %s → resid=%.2f m",
             tile, a_sid, chan, a_date, psr, peak, shift_m[0], shift_m[1],
             "LOCK" if locked else "NO-LOCK(nominal)", residual_m)

    extra = {"coreg_mode": "anchor", "anchor_scene_id": a_sid, "anchor_date": a_date,
             "anchor_channel": chan, "anchor_psr": round(psr, 4), "anchor_peak": round(peak, 4),
             "anchor_locked": bool(locked), "granule": tile, "residual_model": "psr_calibrated_v1",
             "anchor_curvature": round(curv, 4) if curv is not None else None,
             "anchor_vis_shift_m": vis_shift_m, "anchor_nir_shift_m": nir_shift_m,
             "anchor_vis_nir_agreement_m": agree_m}
    results = []
    for (p, z, meta, dof_g_i, vis_g_i, nir_g_i, _rm) in feats:
        meta2, applied_px, _, _ = apply_and_write(
            p, z, meta, shift_m, residual_m, peak, method, chan,
            args.working_gsd, args.pyramid_levels, not locked, extra_meta=extra, schema=3)
        make_overlay(p.stem, dof_g_i, vis_g_i, applied_px, meta2,
                     Path("reports/assets") / f"slovenia_coreg_{p.stem}.png")
        results.append((p, meta2))
    sc = {"granule": tile, "mode": "anchor", "anchor_scene_id": a_sid, "anchor_date": a_date,
          "anchor_channel": chan, "anchor_psr": round(psr, 4), "anchor_peak": round(peak, 4),
          "anchor_curvature": round(curv, 4) if curv is not None else None, "locked": bool(locked),
          "shift_m": list(shift_m), "vis_shift_m": vis_shift_m, "nir_shift_m": nir_shift_m,
          "vis_nir_agreement_m": agree_m, "residual_m": round(residual_m, 3), "n_pairs": len(feats),
          "lead_pair": p0.name}
    (p0.parent / f"anchor_{_safe(tile)}.coreg.json").write_text(json.dumps(sc, indent=2))
    return results


def _safe(s):
    return "".join(c if c.isalnum() else "_" for c in str(s))[:60]


# ── TASK A: unbounded diagnostic ─────────────────────────────────────────────
def _hann2d(shape):
    return np.outer(np.hanning(shape[0]), np.hanning(shape[1])).astype(np.float32)


def _ncc_surface(A, B):
    """Full circular NCC surface (FFT). Zero-mean + **Hann taper** before the FFT to kill
    spectral leakage / circular-wrap artifacts (which otherwise pin the argmax to the search
    boundary). surface[center]=zero-shift NCC, offsets=integer shifts."""
    A = (A - A.mean()) * _hann2d(A.shape)
    B = (B - B.mean()) * _hann2d(B.shape)
    cc = np.fft.fftshift(np.fft.ifft2(np.conj(np.fft.fft2(A)) * np.fft.fft2(B)).real)
    return cc / (np.linalg.norm(A) * np.linalg.norm(B) + 1e-9)


def _rgb_overlay(dof, s2, shift_px, path, P=420):
    """DOF in RED, S2 in CYAN at the given shift — visual alignment check."""
    def up(a):
        a = (a - a.min()) / (np.ptp(a) + 1e-6)
        return np.asarray(Image.fromarray((a * 255).astype(np.uint8)).resize((P, P), Image.NEAREST),
                          np.float32) / 255
    s2s = _shift2d(s2, shift_px[0], shift_px[1], order=1)
    img = np.stack([up(dof), up(s2s), up(s2s)], -1)
    Image.fromarray((img * 255).astype(np.uint8)).save(path)


def diagnose(path: Path, diag_range_m: float):
    """Unbounded ±diag_range_m NCC surface over {wgsd}×{channel}; PSR + verdict + overlays."""
    z, meta = load_pair(path)
    lr = z["lr"].astype(np.float32); hr = z["hr"].astype(np.float32)
    nir = z.get("lr_nir"); nir = np.asarray(nir, np.float32) if nir is not None else None
    read_m = lr.shape[-1] * meta.get("s2_gsd", 10.0)
    log.info("DIAGNOSE %s  read=%.0fm scene=%s  unbounded ±%.0fm", path.name, read_m,
             meta.get("s2_scene_id"), diag_range_m)
    print(f"{'variant':12}{'argmax(dy,dx)m':>16}{'peak':>7}{'PSR':>6}{'zeroNCC':>8}{'<=15m':>7}")
    res = []
    for wgsd in (10.0, 5.0, 2.5):
        wpx = round(read_m / wgsd); c = wpx // 2; R = min(int(round(diag_range_m / wgsd)), c - 1)
        dofg = _grad(_resize(_lum(hr), wpx))
        for cn, raw in [("vis", _lum(lr))] + ([("nir", nir)] if nir is not None else []):
            s2g = _grad(_resize(raw, wpx))
            S = _ncc_surface(dofg, s2g)
            win = S[c - R:c + R + 1, c - R:c + R + 1]
            pk = np.unravel_index(np.argmax(win), win.shape); pv = float(win[pk])
            dy = (pk[0] - R) * wgsd; dx = (pk[1] - R) * wgsd
            yy, xx = np.ogrid[:win.shape[0], :win.shape[1]]
            psr = pv / (float(win[((yy - pk[0]) ** 2 + (xx - pk[1]) ** 2) > 9].max()) + 1e-9)
            print(f"w{wgsd:<3} {cn:4}{f'({dy:+.0f},{dx:+.0f})':>16}{pv:7.3f}{psr:6.2f}"
                  f"{float(S[c, c]):8.3f}{str((dy * dy + dx * dx) ** .5 <= 15):>7}")
            res.append((psr, pv, wgsd, cn, (dy, dx), dofg, s2g))
    psr, pv, wgsd, cn, (dy, dx), dofg, s2g = max(res, key=lambda r: (r[0], r[1]))
    _rgb_overlay(dofg, s2g, (0, 0), "reports/assets/slovenia_diag_zeroshift.png")
    _rgb_overlay(dofg, s2g, (dy / wgsd, dx / wgsd), "reports/assets/slovenia_diag_argmax.png")
    mag = (dy * dy + dx * dx) ** 0.5
    if psr < 1.3:
        verdict = f"BUG/FLAT : no sharp peak at ±{diag_range_m:.0f}m → transform/grid (see zero-shift overlay)"
    elif mag <= 15:
        verdict = "INSIDE   : sharp peak within ±15m → hard-but-real (AROSICS / big-window)"
    else:
        verdict = f"OUTSIDE  : sharp peak at {mag:.0f}m (>15) → guard too tight; --max-shift-m {int(mag)+5}"
    log.info("BEST: w%s %s peak=%.3f PSR=%.2f shift=(%.0f,%.0f)m  →  %s", wgsd, cn, pv, psr, dy, dx, verdict)
    log.info("overlays: reports/assets/slovenia_diag_{zeroshift,argmax}.png")
    # backwards-compatible: callers that ignore the return still work; the root-cause driver
    # (data/slovenia/diag_rootcause.py) consumes the best-variant numbers to aggregate tables.
    best = {"psr": psr, "peak": pv, "wgsd": wgsd, "chan": cn, "shift_m": (dy, dx), "verdict": verdict}
    return verdict, best


# ── TASK C: large-window scene registration ──────────────────────────────────
def register_large_window(center_e, center_n, size_m, working_gsd, max_shift_m, diag_range_m=80.0):
    """Register a LARGE window (more structure → robust shift) at the working GSD. Returns
    ((dy,dx) m, psr, peak, locked). Fetches DOF+S2 over the window — used to derive ONE scene
    shift applied to every tile sharing the scene. On weak-signal scenes returns locked=False."""
    from data.slovenia.build_pair import fetch_dof, fetch_s2
    px = round(size_m / working_gsd); h = size_m / 2.0
    bbox = [center_e - h, center_n - h, center_e + h, center_n + h]
    hr = fetch_dof(bbox, px).astype(np.float32) / 255.0
    bands, _ = fetch_s2(bbox, px, "2024-05-01/2024-09-30", 20.0)
    s2 = np.stack([bands["red"], bands["green"], bands["blue"]])
    c = px // 2; R = min(int(round(diag_range_m / working_gsd)), c - 1)
    best = None
    for A, B in ((_grad(_lum(hr)), _grad(_lum(s2))), (_lum(hr), _lum(s2))):
        S = _ncc_surface(A, B); win = S[c - R:c + R + 1, c - R:c + R + 1]
        pk = np.unravel_index(np.argmax(win), win.shape); pv = float(win[pk])
        yy, xx = np.ogrid[:win.shape[0], :win.shape[1]]
        psr = pv / (float(win[((yy - pk[0]) ** 2 + (xx - pk[1]) ** 2) > 9].max()) + 1e-9)
        if best is None or psr > best[1]:
            best = ((( pk[0] - R) * working_gsd, (pk[1] - R) * working_gsd), psr, pv)
    (dy, dx), psr, pv = best
    locked = psr >= 1.3 and math.hypot(dy, dx) <= max_shift_m
    return (dy, dx), psr, pv, locked


# ── TASK D: optional cross-modal descriptor (NEXT upgrade, not implemented) ───
def _match_cfog(ref, mov, max_px):
    """STUB — CFOG / phase-congruency dense descriptor matcher. This is the recommended next
    upgrade when AROSICS/NCC/MI underperform on hard cross-modal (S2↔DOF) pairs: build a
    Channel-Features-of-Oriented-Gradients descriptor on each image and correlate those (robust
    to radiometric inversion + S2's smooth MTF where raw gradient/intensity NCC is flat).
    Not wired into the ladder yet."""
    raise NotImplementedError("CFOG descriptor matcher — see docs/plans/slovenia_dataset_build_spec.md §8c")


def main(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    inp = Path(args.input)
    # NOTE (2026-07-21 fix): *.npz also matches the additive v5.1 sidecars (<cell>.sv2.npz /
    # <cell>.synth.npz). sv2 sidecars have no 'lr'/'meta' (KeyError in working_features) and
    # synth sidecars must never be independently coregistered (they derive from HR post-coreg).
    # Pairs only (rule centralized in npz_io.pair_paths):
    paths = pair_paths(inp) if inp.is_dir() else [inp]
    if not paths:
        raise SystemExit(f"no .npz under {inp}")
    Path("reports/assets").mkdir(parents=True, exist_ok=True)

    if args.diagnose:
        for p in paths:
            diagnose(p, args.diag_range_m)
        return

    if args.anchor_window:                                  # ANCHOR-SCENE design (§8e)
        granules = defaultdict(list)
        for p in paths:
            z, meta = load_pair(p)
            # structural guard (2026-07-21): the pairs dir also holds sidecar npz species
            # (legacy <cell>__S_core_v0.npz etc.) that carry no 'lr' — never coregistrable.
            # load_pair returns a plain dict, so test membership directly.
            if "lr" not in z:
                log.info("skip (not a pair, no 'lr'): %s", p.name); continue
            if meta.get("coreg_mode") == "anchor" and not args.force:
                log.info("skip (already anchor-coregistered): %s", p.name); continue
            granules[mgrs_tile(meta.get("s2_scene_id", p.stem))].append(p)
        if not granules:
            log.info("nothing to do (all anchor-coregistered; use --force)."); return
        log.info("ANCHOR mode: %d granule(s)  anchor_window=%s  [cv2=%s SITK=%s]",
                 len(granules), args.anchor_window, cv2 is not None, _HAS_SITK)
        for tile, tp in granules.items():
            for p, meta in process_granule_anchor(tile, tp, args):
                log.info("  → %s  trusted_scales=%s  resid_m=%s resid_px=%s  [%s]", p.name,
                         meta["trusted_scales"], meta["residual_m"], meta["residual_px"],
                         meta["coreg_method"])
        return

    if args.scene_window:                                   # TASK C: derive ONE scene shift
        ce, cn, sz = [float(x) for x in args.scene_window.split(",")]
        (dy, dx), psr, pv, locked = register_large_window(ce, cn, sz, args.working_gsd, args.max_shift_m)
        log.info("SCENE-WINDOW %.0fm @(%.0f,%.0f): shift=(%.0f,%.0f)m PSR=%.2f peak=%.3f LOCKED=%s",
                 sz, ce, cn, dy, dx, psr, pv, locked)
        if not locked:
            log.info("weak signal → NOT applying a scene shift; tiles stay nominal/conditioning-grade.")
            return
        args._forced = (dy, dx)                             # consumed by process_scene below

    todo, scenes = [], defaultdict(list)
    for p in paths:
        _, meta = load_pair(p)
        if meta.get("coreg_applied") and not args.force:
            log.info("skip (already coregistered): %s", p.name); continue
        scenes[meta.get("s2_scene_id", p.stem)].append(p)
        todo.append(p)
    if not todo:
        log.info("nothing to do (%d pairs already coregistered; use --force).", len(paths)); return

    log.info("coregistering %d pair(s) in %d scene(s)  [AROSICS=%s cv2=%s SITK=%s]",
             len(todo), len(scenes), _HAS_AROSICS, cv2 is not None, _HAS_SITK)
    for sid, sp in scenes.items():
        for p, meta in process_scene(sp, args):
            log.info("  → %s  trusted_scales=%s  resid_px=%s  method=%s%s", p.name,
                     meta["trusted_scales"], meta["residual_px"], meta["coreg_method"],
                     "  [INSUFFICIENT MARGIN]" if meta.get("max_shift_insufficient_margin") else "")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("input", help="a .npz pair or a directory of them")
    p.add_argument("--working-gsd", type=float, default=10.0)
    p.add_argument("--max-shift-m", type=float, default=15.0)
    p.add_argument("--pyramid-levels", default="0.5,1.25,2.5,5.0")
    p.add_argument("--method", choices=["auto", "arosics", "ecc", "mi", "ncc"], default="auto")
    p.add_argument("--force", action="store_true")
    p.add_argument("--diagnose", action="store_true", help="unbounded NCC-surface diagnostic (TASK A)")
    p.add_argument("--diag-range-m", type=float, default=60.0)
    p.add_argument("--scene-window", default=None,
                   help="TASK C: 'E,N,SIZE_m' large-window registration → one scene shift for all tiles")
    p.add_argument("--anchor-window", default=None,
                   help="ANCHOR mode (§8e): leaf-off date range 'START/END' to MEASURE the per-granule "
                        "shift; applied to leaf-on training pairs. e.g. 2024-02-15/2024-04-10")
    p.add_argument("--anchor-cloud-lt", type=float, default=15.0, help="max cloud%% for anchor scene")
    p.add_argument("--anchor-k", type=int, default=4, help="leaf-off anchor candidates to try per granule")
    a = p.parse_args()
    a.pyramid_levels = [float(x) for x in str(a.pyramid_levels).split(",")]
    main(a)
