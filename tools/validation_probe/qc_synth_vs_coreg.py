"""
tools/validation_probe/qc_synth_vs_coreg.py — corpus QC: lr_synth vs lr_coreg (CORPUS-SIDE, no model dep)
=========================================================================================================
Stronger QC than the per-split medians in gen time: per-split, per-band distribution stats PLUS a radial
power-spectrum and edge-energy comparison between the synthetic branch (`lr_synth`, sidecars) and the
real branch (`lr_coreg`). Pure NumPy — reads the corpus directly, imports nothing from the model repo.

This is corpus VALIDATION/characterisation, not training. It answers: is `lr_synth` distribution- and
frequency-consistent with real S2 per split, and numerically clean?

    source scripts/_env.sh
    python -m tools.validation_probe.qc_synth_vs_coreg                 # all splits
    python -m tools.validation_probe.qc_synth_vs_coreg --max-per-split 100 --plot
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
from pathlib import Path

import numpy as np

log = logging.getLogger("qc_synth_vs_coreg")
CORPUS = "data/sat_data/slovenia_corpus"
BANDS = ["R", "G", "B"]
PCTS = [1, 5, 50, 95, 99]


def split_names(corpus: Path):
    rows = list(csv.DictReader(open(corpus / "manifest.csv")))
    by = {}
    for r in rows:
        if r.get("quarantine") == "True":
            continue
        by.setdefault(r.get("split", "?"), []).append(r["name"])
    return by


def _load(corpus, name):
    z = np.load(corpus / "pairs" / f"{name}.npz", allow_pickle=True)
    cor = z["lr_coreg"].astype(np.float32) if "lr_coreg" in z.files else None
    cor_nir = z["lr_nir_coreg"].astype(np.float32) if "lr_nir_coreg" in z.files else None
    sp = corpus / "pairs" / f"{name}.synth.npz"
    syn = syn_nir = None
    if sp.exists():
        zz = np.load(sp, allow_pickle=True)
        syn = zz["lr_synth"].astype(np.float32) if "lr_synth" in zz.files else None
        syn_nir = zz["lr_synth_nir"].astype(np.float32) if "lr_synth_nir" in zz.files else None
    elif "lr_synth" in z.files:
        syn = z["lr_synth"].astype(np.float32)
    return cor, syn, cor_nir, syn_nir


def band_stats(vals):
    return {"mean": float(np.mean(vals)), "median": float(np.median(vals)), "std": float(np.std(vals)),
            **{f"p{p}": float(np.percentile(vals, p)) for p in PCTS}}


def radial_psd(img2d):
    """Mean radial power spectral density of a 2D array → 1D profile over normalised radius bins."""
    f = np.fft.fftshift(np.fft.fft2(img2d - img2d.mean()))
    power = np.abs(f) ** 2
    h, w = img2d.shape
    cy, cx = h // 2, w // 2
    y, x = np.ogrid[:h, :w]
    r = np.sqrt((y - cy) ** 2 + (x - cx) ** 2).astype(int)
    nb = min(cy, cx)
    tbin = np.bincount(r.ravel(), power.ravel())[:nb]
    nbin = np.bincount(r.ravel())[:nb]
    return tbin / np.maximum(nbin, 1)


def edge_energy(img2d):
    gy, gx = np.gradient(img2d.astype(np.float32))
    return float(np.mean(np.sqrt(gy ** 2 + gx ** 2)))


def run(corpus: Path, max_per_split: int):
    by = split_names(corpus)
    report, issues = {}, []
    psd_curves = {}
    for split, names in by.items():
        if max_per_split:
            names = names[:max_per_split]
        acc = {"synth": [[], [], []], "coreg": [[], [], []]}
        edge = {"synth": [], "coreg": []}
        psd = {"synth": [], "coreg": []}
        nfreq = {"synth": [], "coreg": []}     # high-frequency energy fraction (radius > 0.5·max)
        n = {"synth": 0, "coreg": 0}
        nir_acc = {"synth_nir": [], "coreg_nir": []}   # optional NIR (lr_synth_nir vs lr_nir_coreg)
        for name in names:
            cor, syn, cor_nir, syn_nir = _load(corpus, name)
            if syn_nir is not None:
                nir_acc["synth_nir"].append(syn_nir.ravel())
            if cor_nir is not None:
                nir_acc["coreg_nir"].append(cor_nir.ravel())
            for src, arr in (("coreg", cor), ("synth", syn)):
                if arr is None:
                    continue
                if not np.isfinite(arr).all():
                    issues.append(f"{name}: {src} NaN/inf")
                if src == "synth" and (arr.min() < -1e-4 or arr.max() > 2.0):
                    issues.append(f"{name}: synth out of range [{arr.min():.3f},{arr.max():.3f}]")
                for b in range(3):
                    acc[src][b].append(arr[b].ravel())
                lum = arr.mean(0)
                edge[src].append(edge_energy(lum))
                p = radial_psd(lum)
                psd[src].append(p)
                hf = p[len(p) // 2:].sum() / max(p.sum(), 1e-9)
                nfreq[src].append(hf)
                n[src] += 1
        st = {"n_coreg": n["coreg"], "n_synth": n["synth"], "synth": {}, "coreg": {},
              "edge_energy": {}, "hf_energy_frac": {}}
        for src in ("synth", "coreg"):
            for b in range(3):
                if acc[src][b]:
                    st[src][BANDS[b]] = band_stats(np.concatenate(acc[src][b]))
            if edge[src]:
                st["edge_energy"][src] = float(np.mean(edge[src]))
                st["hf_energy_frac"][src] = float(np.mean(nfreq[src]))
        # optional NIR comparison (only populated once the DOF050IR / lr_synth_nir branch is built)
        st["nir"] = {"n_synth_nir": len(nir_acc["synth_nir"]), "n_coreg_nir": len(nir_acc["coreg_nir"])}
        for src in ("synth_nir", "coreg_nir"):
            if nir_acc[src]:
                st["nir"][src] = band_stats(np.concatenate(nir_acc[src]))
        # mean radial PSD curves (trim to common length)
        if psd["synth"] and psd["coreg"]:
            L = min(min(len(p) for p in psd["synth"]), min(len(p) for p in psd["coreg"]))
            psd_curves[split] = {s: np.mean([p[:L] for p in psd[s]], axis=0).tolist()
                                 for s in ("synth", "coreg")}
        report[split] = st
    return report, issues, psd_curves


def print_report(report, issues):
    print("\n========== lr_synth vs lr_coreg — per-split distribution + frequency QC ==========")
    for split, st in report.items():
        print(f"\n[{split}]  synth={st['n_synth']}  coreg={st['n_coreg']}")
        print(f"  {'band':4s} {'src':6s} {'mean':>8s} {'median':>8s} {'std':>8s}"
              + "".join(f" {f'p{p}':>7s}" for p in PCTS))
        for b in BANDS:
            for src in ("synth", "coreg"):
                s = st[src].get(b)
                if s:
                    print(f"  {b:4s} {src:6s} {s['mean']:8.4f} {s['median']:8.4f} {s['std']:8.4f}"
                          + "".join(f" {s[f'p{p}']:7.4f}" for p in PCTS))
        ee, hf = st["edge_energy"], st["hf_energy_frac"]
        if ee:
            print(f"  edge energy  synth={ee.get('synth', float('nan')):.4f}  "
                  f"coreg={ee.get('coreg', float('nan')):.4f}   "
                  f"hf-energy-frac synth={hf.get('synth', float('nan')):.3f} "
                  f"coreg={hf.get('coreg', float('nan')):.3f}")
        nir = st.get("nir", {})
        if nir.get("n_synth_nir") or nir.get("n_coreg_nir"):
            sn, cn = nir.get("synth_nir"), nir.get("coreg_nir")
            print(f"  NIR  synth_nir(n={nir['n_synth_nir']})"
                  + (f" med={sn['median']:.4f}" if sn else "")
                  + f"  coreg_nir(n={nir['n_coreg_nir']})"
                  + (f" med={cn['median']:.4f}" if cn else ""))
    print(f"\n  numeric issues (NaN/inf/range): {len(issues)}")
    for s in issues[:15]:
        print("   !", s)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=CORPUS)
    ap.add_argument("--max-per-split", dest="max_per_split", type=int, default=0)
    ap.add_argument("--out", default="reports/qc_synth_vs_coreg.json")
    ap.add_argument("--plot", action="store_true", help="also write a radial-PSD comparison PNG")
    a = ap.parse_args()
    corpus = Path(a.corpus)
    report, issues, psd = run(corpus, a.max_per_split)
    print_report(report, issues)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"report": report, "issues": issues, "radial_psd": psd}, indent=2))
    print(f"\nwrote {a.out}")
    if a.plot:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            sp = [s for s in psd]
            fig, axs = plt.subplots(1, len(sp), figsize=(5 * len(sp), 4), squeeze=False)
            for i, split in enumerate(sp):
                ax = axs[0][i]
                for src, c in (("coreg", "tab:blue"), ("synth", "tab:orange")):
                    y = np.asarray(psd[split][src]); x = np.arange(len(y)) / len(y)
                    ax.semilogy(x, y, c, label=src)
                ax.set_title(f"radial PSD [{split}]"); ax.set_xlabel("norm. freq"); ax.legend()
            png = a.out.replace(".json", "_psd.png")
            fig.tight_layout(); fig.savefig(png, dpi=110)
            print(f"wrote {png}")
        except Exception as e:
            log.warning("plot skipped (%s)", repr(e)[:100])


if __name__ == "__main__":
    main()
