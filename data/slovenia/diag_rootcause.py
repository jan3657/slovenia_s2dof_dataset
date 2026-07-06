"""
data/slovenia/diag_rootcause.py
===============================
Root-cause driver for the FLAT S2->DOF cross-modal correlation (spec §8c). Discriminates the
binding constraint among CONTENT/SCALE, MODALITY, and DATE without committing to the expensive
date-matching build. CPU + network only. Does NOT install AROSICS or implement CFOG.

EXP2  multi-date S2 sweep: hold the DOF tile FIXED (reuse the exact hr from ljubljana_centre.npz),
      pull ~6 low-cloud S2 acquisitions across the year over the SAME AOI, run the existing
      coregister_pairs.diagnose() on each. -> does PSR vary with S2 date?
SANITY mono-modal: register two of the fetched S2 dates against each other (same modality) ->
      must show a sharp peak; proves the matcher works and isolates the cross-modal gap.

    source scripts/_env.sh
    python data/slovenia/diag_rootcause.py
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np

from data.slovenia.build_pair import fetch_s2
from data.slovenia.coregister_pairs import diagnose, _ncc_surface, _grad, _lum, _resize

log = logging.getLogger(__name__)

REF = Path("data/sat_data/slovenia_v0/ljubljana_centre.npz")
OUT = Path("data/sat_data/slovenia_exp2")
DIAG_RANGE_M = 60.0
# windows spread across the year; fetch_s2 returns the lowest-cloud scene in each window
WINDOWS = [
    ("winter",     "2024-01-01/2024-02-20"),
    ("early_spring","2024-03-01/2024-04-15"),
    ("late_spring","2024-05-01/2024-06-15"),
    ("summer_ref", "2024-07-10/2024-07-25"),   # should recover the 2024-07-18 reference scene
    ("late_summer","2024-08-15/2024-09-30"),
    ("autumn",     "2024-10-15/2024-11-30"),
]


def _psr(dofg, s2g, read_m):
    """Best (peak, PSR, argmax dy,dx m) over wgsd {10,5,2.5} for a gradient pair (mirrors diagnose)."""
    best = None
    for wgsd in (10.0, 5.0, 2.5):
        wpx = round(read_m / wgsd); c = wpx // 2
        R = min(int(round(DIAG_RANGE_M / wgsd)), c - 1)
        A = _grad(_resize(dofg, wpx)); B = _grad(_resize(s2g, wpx))
        S = _ncc_surface(A, B)
        win = S[c - R:c + R + 1, c - R:c + R + 1]
        pk = np.unravel_index(np.argmax(win), win.shape); pv = float(win[pk])
        yy, xx = np.ogrid[:win.shape[0], :win.shape[1]]
        psr = pv / (float(win[((yy - pk[0]) ** 2 + (xx - pk[1]) ** 2) > 9].max()) + 1e-9)
        row = (psr, pv, ((pk[0] - R) * wgsd, (pk[1] - R) * wgsd), wgsd)
        if best is None or row[0] > best[0]:
            best = row
    return best


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    OUT.mkdir(parents=True, exist_ok=True)
    z = dict(np.load(REF, allow_pickle=True))
    refmeta = json.loads(str(z["meta"]))
    hr = z["hr"].astype(np.float32)                       # IDENTICAL DOF across all dates
    bbox_read = refmeta["bbox_read"]
    s2_px = z["lr"].shape[-1]                              # 136 (core 128 + 4px margin each side)
    read_m = s2_px * 10.0
    hr_lum = _lum(hr)                                      # DOF luminance (fixed)
    log.info("REF DOF reused: hr%s read=%.0fm s2_px=%d  ref scene=%s",
             hr.shape, read_m, s2_px, refmeta["s2_scene_id"])

    # ── EXP2: multi-date S2 sweep vs the SAME DOF ────────────────────────────
    rows = []
    s2_cache = {}   # label -> (vis_lum [H,W], date) for the sanity step
    for label, window in WINDOWS:
        try:
            bands, m = fetch_s2(bbox_read, s2_px, window, cloud_lt=20.0, with_nir=True)
        except Exception as e:
            log.warning("EXP2 %-12s window %s : NO clear scene (%s)", label, window, e)
            rows.append((label, window, None, None, None, None, None))
            continue
        lr = np.stack([bands[b] for b in ("red", "green", "blue")]).astype(np.float32)
        nir = bands.get("nir")
        date = m["s2_datetime"][:10]; cloud = m["cloud_pct"]; sid = m["s2_scene_id"]
        s2_cache[label] = (_lum(lr), date)
        # write a schema-compatible npz and run the EXISTING diagnose() on it
        meta = {"name": f"exp2_{label}", "s2_gsd": 10.0, "dof_gsd": refmeta["dof_gsd"],
                "s2_scene_id": sid, "s2_datetime": m["s2_datetime"], "cloud_pct": cloud,
                "bbox_read": bbox_read}
        save = {"lr": lr, "hr": hr, "meta": json.dumps(meta)}
        if nir is not None:
            save["lr_nir"] = np.asarray(nir, np.float32)
        p = OUT / f"exp2_{label}.npz"
        np.savez_compressed(p, **save)
        print(f"\n----- EXP2 {label}  date={date}  cloud={cloud:.1f}%  scene={sid} -----")
        _, best = diagnose(p, DIAG_RANGE_M)
        rows.append((label, window, date, cloud, best["peak"], best["psr"], best["shift_m"]))

    # ── EXP2 summary table ───────────────────────────────────────────────────
    print("\n================ EXP2 SUMMARY: S2 date vs best peak/PSR/argmax (same DOF) ===========")
    print(f"{'window':13}{'date':12}{'cloud%':>8}{'peak':>8}{'PSR':>7}{'argmax(dy,dx)m':>18}")
    psrs = []
    for label, window, date, cloud, peak, psr, sh in rows:
        if date is None:
            print(f"{label:13}{'(none)':12}{'':>8}{'':>8}{'':>7}{'':>18}")
            continue
        psrs.append(psr)
        print(f"{label:13}{date:12}{cloud:8.1f}{peak:8.3f}{psr:7.2f}"
              f"{f'({sh[0]:+.0f},{sh[1]:+.0f})':>18}")
    if psrs:
        print(f"\nEXP2 PSR range across dates: min={min(psrs):.2f} max={max(psrs):.2f} "
              f"spread={max(psrs)-min(psrs):.2f}  (threshold for a real lock: PSR>=1.3)")
        print("CONCLUSION: " + ("PSR VARIES with date -> date/season mismatch is real -> date-window S2."
                                 if max(psrs) >= 1.3 else
                                 "PSR uniformly FLAT (<1.3) across all dates -> dates are NOT the cause "
                                 "-> the gap is MODALITY -> CFOG is the tool."))

    # ── SANITY: mono-modal S2 vs S2 (two dates) ──────────────────────────────
    print("\n================ SANITY: mono-modal S2-vs-S2 lock (same modality) ===================")
    labels = list(s2_cache.keys())
    if len(labels) >= 2:
        (a_lum, a_date), (b_lum, b_date) = s2_cache[labels[0]], s2_cache[labels[-1]]
        psr, pv, sh, wgsd = _psr(a_lum, b_lum, read_m)
        print(f"  {a_date}  vs  {b_date}  (S2 luminance, both modality=S2)")
        print(f"  best: w{wgsd:g}  peak={pv:.3f}  PSR={psr:.2f}  argmax=({sh[0]:+.0f},{sh[1]:+.0f})m")
        print("  CONCLUSION: " + ("SHARP same-modality lock (PSR>=1.3) -> the matcher works; "
                                   "the cross-modal flatness is NOT a matcher bug -> isolates MODALITY/DATE."
                                   if psr >= 1.3 else
                                   "weak even mono-modal (PSR<1.3) -> scene texture itself is low-contrast; "
                                   "re-check on a structured tile."))
    else:
        print("  <2 dates available — sanity skipped")


if __name__ == "__main__":
    main()
