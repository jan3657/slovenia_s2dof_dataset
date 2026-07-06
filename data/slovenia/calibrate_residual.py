"""
data/slovenia/calibrate_residual.py
===================================
CHANGE 2 (spec §8e): calibrate the GEOMETRIC residual against PSR, replacing the proxy
`residual_m = (1-NCC)*gsd` which conflates cross-modal radiometric dissimilarity (cross-modal NCC
ceilings ~0.4-0.5) with geometric localization error and wrongly denies fidelity grade to a clean
(0,0) lock.

Method: on tiles that lock, INJECT known sub-pixel/few-pixel shifts at the working GSD, run the
NCC localizer, and measure recovered-vs-injected error. The localization RMSE (metres) characterizes
the geometric accuracy of a lock; we tabulate RMSE vs the surface PSR so production locks can set
residual_m from their measured PSR. Pairs span PSR ~1.1 (flat) .. ~1.9 (sharp).

    source scripts/_env.sh
    python data/slovenia/calibrate_residual.py
"""
from __future__ import annotations

import logging
import math

import numpy as np

from data.slovenia.build_pair import fetch_s2
from data.slovenia.coregister_pairs import _grad, _lum, _resize, _ncc, _ncc_surface, _shift2d, load_pair

log = logging.getLogger(__name__)
WORKING_GSD = 10.0
INJECT_PX = [0.25, 0.5, 1.0, 2.0, 4.0]      # at working GSD -> {2.5,5,10,20,40} m
CAL_MAX_PX = 6.0                            # recovery search bound (>= max inject + baseline)
DIAG_RANGE_M = 60.0


def _match_c2f(ref, mov, max_px=CAL_MAX_PX):
    """Coarse-to-fine bounded NCC localizer. Returns (dy,dx) px to apply to mov to match ref.
    Integer grid (+/-max, step 1) then a +/-1 px refine at step 0.05 -> ~0.05 px localization."""
    def best_on(rng_y, rng_x, base=(0.0, 0.0)):
        bv, bs = -2.0, base
        for dy in rng_y:
            for dx in rng_x:
                if math.hypot(dy, dx) > max_px + 1e-6:
                    continue
                v = _ncc(ref, _shift2d(mov, dy, dx, order=1))
                if v > bv:
                    bv, bs = v, (float(dy), float(dx))
        return bs
    cy, cx = best_on(np.arange(-max_px, max_px + 1e-6, 1.0),
                     np.arange(-max_px, max_px + 1e-6, 1.0))
    return best_on(np.arange(cy - 1.0, cy + 1.0 + 1e-6, 0.05),
                   np.arange(cx - 1.0, cx + 1.0 + 1e-6, 0.05))


def _psr(dof_g, s2_g):
    """Surface PSR + integer argmax (within +/-DIAG_RANGE_M), as in diagnose()."""
    wpx = dof_g.shape[0]; c = wpx // 2; R = min(int(round(DIAG_RANGE_M / WORKING_GSD)), c - 1)
    S = _ncc_surface(dof_g, s2_g); win = S[c - R:c + R + 1, c - R:c + R + 1]
    pk = np.unravel_index(np.argmax(win), win.shape); pv = float(win[pk])
    yy, xx = np.ogrid[:win.shape[0], :win.shape[1]]
    psr = pv / (float(win[((yy - pk[0]) ** 2 + (xx - pk[1]) ** 2) > 9].max()) + 1e-9)
    return psr, pv


def recovery_rmse(dof_g, s2_g):
    """Inject known shifts, measure recovered-vs-expected localization error (metres). Returns RMSE."""
    s0 = _match_c2f(dof_g, s2_g)                          # baseline lock (shift to align s2->dof)
    errs = []
    for mag in INJECT_PX:
        for inj in [(mag, 0.0), (0.0, mag), (-mag, 0.0), (0.0, -mag)]:
            moved = _shift2d(s2_g, inj[0], inj[1], order=1)
            r = _match_c2f(dof_g, moved)
            expected = (s0[0] - inj[0], s0[1] - inj[1])   # see module docstring derivation
            errs.append(math.hypot(r[0] - expected[0], r[1] - expected[1]))
    return math.sqrt(np.mean(np.square(errs))) * WORKING_GSD, s0


def feats_from_npz(path):
    z, meta = load_pair(path)
    wpx = round(z["lr"].shape[-1] * meta.get("s2_gsd", 10.0) / WORKING_GSD)
    dof_g = _grad(_resize(_lum(z["hr"].astype(np.float32)), wpx))
    s2_g = _grad(_resize(_lum(z["lr"].astype(np.float32)), wpx))
    return dof_g, s2_g


def feats_leafoff_anchor(ref_npz, window):
    """DOF from ref pair; S2 from a leaf-off acquisition over the same AOI (same granule preferred)."""
    z, meta = load_pair(ref_npz)
    bbox = meta["bbox_read"]; px = z["lr"].shape[-1]
    wpx = round(px * meta.get("s2_gsd", 10.0) / WORKING_GSD)
    bands, m = fetch_s2(bbox, px, window, cloud_lt=15.0, with_nir=False)
    s2 = np.stack([bands[c] for c in ("red", "green", "blue")]).astype(np.float32)
    dof_g = _grad(_resize(_lum(z["hr"].astype(np.float32)), wpx))
    s2_g = _grad(_resize(_lum(s2), wpx))
    return dof_g, s2_g, m["s2_datetime"][:10], m["s2_scene_id"]


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pairs = []  # (label, dof_g, s2_g, note)
    pairs.append(("btc_leafon", *feats_from_npz("data/sat_data/slovenia_exp1/btc_industrial.npz"),
                  "08-07 structured retail/industrial"))
    pairs.append(("brnik_leafon", *feats_from_npz("data/sat_data/slovenia_exp1/brnik_airport.npz"),
                  "08-07 airport (flat aprons, broad peak)"))
    pairs.append(("ljubljana_leafon", *feats_from_npz("data/sat_data/slovenia_v0/ljubljana_centre.npz"),
                  "07-18 leaf-on (flat reference)"))
    dof_g, s2_g, d, sid = feats_leafoff_anchor("data/sat_data/slovenia_v0/ljubljana_centre.npz",
                                               "2024-03-10/2024-03-31")
    pairs.append(("ljubljana_leafoff", dof_g, s2_g, f"leaf-off anchor {d} ({sid})"))

    print(f"\n{'tile':20}{'PSR':>6}{'peak':>7}{'RMSE_m':>9}{'RMSE_px':>9}  note")
    table = []
    for label, dofg, s2g, note in pairs:
        psr, pv = _psr(dofg, s2g)
        rmse_m, s0 = recovery_rmse(dofg, s2g)
        table.append((psr, rmse_m))
        print(f"{label:20}{psr:6.2f}{pv:7.3f}{rmse_m:9.2f}{rmse_m/WORKING_GSD:9.3f}  {note}")

    table.sort()
    print("\n# calibrated PSR -> localization-RMSE table (metres @working_gsd), sorted by PSR:")
    print("PSR_RESIDUAL_TABLE_M = [")
    for psr, rmse in table:
        print(f"    ({psr:.3f}, {rmse:.3f}),")
    print("]")
    # quick fit: residual_px = a/(PSR-1) + b  (monotone decreasing in PSR)
    P = np.array([t[0] for t in table]); Rm = np.array([t[1] for t in table]) / WORKING_GSD
    A = np.vstack([1.0 / (P - 1.0), np.ones_like(P)]).T
    (a, b), *_ = np.linalg.lstsq(A, Rm, rcond=None)
    print(f"\n# fit residual_px ~= {a:.3f}/(PSR-1) + {b:.3f}   (px @working_gsd; *gsd for metres)")
    for psr in (1.3, 1.4, 1.6, 1.9, 2.2):
        print(f"#   PSR {psr:.1f} -> residual_px {a/(psr-1)+b:6.3f} -> @2.5m level {(a/(psr-1)+b)*WORKING_GSD/2.5:5.2f}px")


if __name__ == "__main__":
    main()
