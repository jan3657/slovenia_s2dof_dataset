#!/usr/bin/env python
"""Measure the v3 residual-MTF kernel from paired real/synth spectra.

For a stratified crop sample: synth = stages 1-5a (v2.1 harmonisation maps,
no noise, no kernel); real = median composite of clean burst frames on the
conditioning grid (median suppresses sensor noise and temporal change).
The per-band median log spectral ratio real/synth over crops gives
|H(f)|² on the conditioning grid; |H| is clamped, smoothed, forced
non-increasing, converted to the 10 m grid's frequency axis, and inverted
into a small windowed FIR (9×9) with unit DC gain.

  python scripts/lr_synth_fit_mtf.py --sample 300 \
      --harmonisation reports/lr_synth_v2.1_harmonisation.json \
      --out reports/lr_synth_v3_mtf.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from PIL import Image

from data.sidecars import contract, lr_fidelity, lr_synth, lr_synth_build

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lr_synth_fidelity import stratified_sample  # noqa: E402

BAND_LO, BAND_HI = 0.04, 0.44     # cond-grid cycles/px used for the fit
KSIZE = 9


def radial_ps(img, nbins=64):
    return lr_fidelity.radial_power_spectrum(img, nbins)


def build_kernel(freqs_cond, H, ksize=KSIZE, n=64):
    """Radial |H|(f_cond) → windowed FIR on the 10 m grid, sum = 1."""
    f10 = np.fft.fftfreq(n)
    rad10 = np.hypot(f10[:, None], f10[None, :])
    # ground freq: f_cond = 0.8 * f_10m  (8 m vs 10 m pixels)
    Hgrid = np.interp(0.8 * rad10, freqs_cond, H,
                      left=1.0, right=float(H[-1]))
    h = np.real(np.fft.ifft2(Hgrid))
    h = np.fft.fftshift(h)
    c = n // 2
    r = ksize // 2
    k = h[c - r:c + r + 1, c - r:c + r + 1]
    win = np.hanning(ksize + 2)[1:-1]
    k = k * (win[:, None] * win[None, :])
    return k / k.sum()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=300)
    ap.add_argument("--seed", type=int, default=20260819)
    ap.add_argument("--metadata", type=Path,
                    default=contract.EXPORT_ROOT / "metadata.parquet")
    ap.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    ap.add_argument("--s2stack-root", type=Path,
                    default=contract.SIDECAR_ROOT / "s2stack_v1")
    ap.add_argument("--harmonisation", type=Path, required=True)
    ap.add_argument("--out", type=Path,
                    default=Path("reports/lr_synth_v3_mtf.json"))
    args = ap.parse_args(argv)

    harm = json.loads(args.harmonisation.read_text())
    params = lr_synth.make_params(harmonisation=harm, noise_mode="none",
                                  exposure_mode="none")

    meta = pd.read_parquet(args.metadata,
                           columns=lr_synth_build.META_COLUMNS
                           + ["cover_proportions"])
    sample = stratified_sample(meta, args.sample, args.seed)
    s2 = pd.read_parquet(args.s2stack_root / "index.parquet").set_index("crop_id")

    log_ratios = [[], [], []]
    freqs = None
    used = 0
    for i, row in enumerate(sample.itertuples(index=False)):
        if row.crop_id not in s2.index or s2.loc[row.crop_id].status != "ok":
            continue
        png = lr_synth_build.crop_png_path(args.export_root, row)
        npz_path = args.s2stack_root / "npz" / f"{row.crop_id}.npz"
        if not png.exists() or not npz_path.exists():
            continue
        bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
        with np.load(npz_path, allow_pickle=False) as z:
            frames, fvalid = lr_fidelity.s2_burst_to_cond(z, bbox, row.crs)
            cleanm, _, _ = lr_fidelity.burst_masks_cond(z, bbox, row.crs)
        good = [fi for fi in range(frames.shape[0])
                if (fvalid[fi] & cleanm[fi]).mean() > 0.95]
        if len(good) < 3:
            continue
        median = np.median(frames[good], axis=0)
        hr = np.asarray(Image.open(png).convert("RGB"))
        lr, _ = lr_synth.degrade_full(hr, row._asdict(), params)
        for c in range(3):
            f, ps = radial_ps(lr[c])
            _, pr = radial_ps(median[c])
            ok = (ps > 0) & (pr > 0)
            lr_ = np.full_like(ps, np.nan)
            lr_[ok] = np.log(pr[ok] / ps[ok])
            log_ratios[c].append(lr_)
            freqs = f
        used += 1
        if used % 25 == 0:
            print(f"{used} crops used ({i + 1} scanned)", flush=True)

    if used < 30:
        sys.exit(f"only {used} usable crops — refusing to fit")

    band = (freqs >= BAND_LO) & (freqs <= BAND_HI)
    curves = {}
    Hs = []
    for c, b in enumerate("RGB"):
        R = np.exp(np.nanmedian(np.stack(log_ratios[c]), axis=0))
        H2 = np.clip(R, 0.2, 1.0)
        H = np.sqrt(H2)
        H[~band & (freqs < BAND_LO)] = 1.0
        # smooth then enforce non-increasing over the fit band
        Hs_m = np.convolve(H, np.ones(3) / 3, mode="same")
        Hs_m[0], Hs_m[-1] = H[0], H[-1]
        Hs_m[freqs < BAND_LO] = 1.0
        Hs_m = np.minimum.accumulate(Hs_m)
        curves[b] = {"freqs_cond": freqs.tolist(), "H": Hs_m.tolist(),
                     "raw_ratio": R.tolist()}
        Hs.append(Hs_m)

    # one shared kernel (the three curves are nearly identical in practice;
    # per-band kernels would triple the convolution cost for little gain) —
    # use the mean curve, record all three
    Hmean = np.mean(Hs, axis=0)
    kernel = build_kernel(freqs, Hmean)

    out = {
        "kernel": kernel.tolist(),
        "ksize": KSIZE,
        "curves": curves,
        "H_mean": Hmean.tolist(),
        "band": [BAND_LO, BAND_HI],
        "n_crops": used,
        "harmonisation": str(args.harmonisation),
        "note": "H measured on cond grid; kernel on the 10 m grid "
                "(f_cond = 0.8 f_10)",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out))
    print(f"wrote {args.out}")
    mid = (freqs >= 0.1) & (freqs <= 0.3)
    print("mean |H| in 0.1-0.3 cyc/px:", float(Hmean[mid].mean()))
    print("kernel center:", kernel[KSIZE // 2, KSIZE // 2].round(4),
          "| sum:", float(kernel.sum()))


if __name__ == "__main__":
    main()
