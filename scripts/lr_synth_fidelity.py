#!/usr/bin/env python
"""§4 fidelity harness for lr_synth_v2.

Measures, on a stratified crop sample (source_id × built-up tercile):
radiometric distribution, chain PSF, radial power spectrum, edge-energy
distribution, high-frequency power — and, when s2stack_v1 payloads exist,
the same metrics on real burst frames brought to the conditioning grid with
the SAME shared operator, including the explicit excess-spectral-power ratio
above ~0.4 cycles/px. Writes a JSON the report document is rendered from.

  python scripts/lr_synth_fidelity.py --sample 400 --out reports/lr_synth_v2_fidelity.json
      [--params $VEGA_DATA/sidecars/lr_synth_v2/degrade_params.json | --preliminary]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from PIL import Image

from data.sidecars import contract, cond_grid, lr_fidelity, lr_synth, lr_synth_build

BANDS = ["R", "G", "B"]
QGRID = np.linspace(0, 1, 201)
EDGE_Q = np.linspace(0, 1, 101)


def stratified_sample(meta: pd.DataFrame, n: int, seed: int) -> pd.DataFrame:
    df = meta.copy()
    df["builtup"] = [json.loads(c).get("built_up", 0.0)
                     for c in df.cover_proportions]
    df["stratum"] = (df.source_id + ":" +
                     pd.cut(df.builtup, [-0.01, 0.02, 0.15, 1.01],
                            labels=["low", "mid", "high"]).astype(str))
    rng = np.random.default_rng(seed)
    take = []
    strata = df.groupby("stratum", observed=True)
    quota = {s: max(1, int(round(n * len(g) / len(df))))
             for s, g in strata}
    for s, g in strata:
        k = min(quota[s], len(g))
        take.append(g.iloc[rng.choice(len(g), size=k, replace=False)])
    return pd.concat(take).reset_index(drop=True)


def crop_metrics(imgs_by_band, valid=None):
    """Per-band metrics for one crop; imgs_by_band [3,128,128] float."""
    out = {}
    for c, b in enumerate(BANDS):
        img = imgs_by_band[c]
        v = np.ones(img.shape, bool) if valid is None else valid
        f, p = lr_fidelity.radial_power_spectrum(img)
        out[b] = {
            "pixels": img[v],
            "spectrum": p,
            "freqs": f,
            "hf025": lr_fidelity.hf_power_fraction(f, p, 0.25),
            "hf040": lr_fidelity.hf_power_fraction(f, p, 0.40),
            "edge": lr_fidelity.edge_energy(img),
        }
    return out


def aggregate(per_crop: list[dict]) -> dict:
    agg = {}
    for c, b in enumerate(BANDS):
        px = np.concatenate([m[b]["pixels"].ravel() for m in per_crop])
        edges = np.concatenate([m[b]["edge"] for m in per_crop])
        spectra = np.stack([m[b]["spectrum"] for m in per_crop])
        agg[b] = {
            "quantiles_q": QGRID.tolist(),
            "quantiles": np.quantile(px, QGRID).tolist(),
            "mean": float(px.mean()), "std": float(px.std()),
            "spectrum_freqs": per_crop[0][b]["freqs"].tolist(),
            "spectrum_mean": spectra.mean(axis=0).tolist(),
            "hf025_mean": float(np.mean([m[b]["hf025"] for m in per_crop])),
            "hf040_mean": float(np.mean([m[b]["hf040"] for m in per_crop])),
            "edge_quantiles_q": EDGE_Q.tolist(),
            "edge_quantiles": np.quantile(edges, EDGE_Q).tolist(),
        }
    return agg


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=400)
    ap.add_argument("--seed", type=int, default=20260818)
    ap.add_argument("--metadata", type=Path,
                    default=contract.EXPORT_ROOT / "metadata.parquet")
    ap.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    ap.add_argument("--s2stack-root", type=Path,
                    default=contract.SIDECAR_ROOT / "s2stack_v1")
    ap.add_argument("--params", type=Path, default=None)
    ap.add_argument("--preliminary", action="store_true",
                    help="run stages 1-4 only (no harmonisation/noise)")
    ap.add_argument("--out", type=Path,
                    default=Path("reports/lr_synth_v2_fidelity.json"))
    ap.add_argument("--psf-phases", type=int, default=4)
    args = ap.parse_args(argv)

    if args.params:
        params = json.loads(args.params.read_text())
    elif args.preliminary:
        params = lr_synth.make_params(harmonisation_mode="none",
                                      noise_mode="none")
    else:
        raise SystemExit("pass --params or --preliminary")

    meta = pd.read_parquet(args.metadata,
                           columns=lr_synth_build.META_COLUMNS
                           + ["cover_proportions"])
    sample = stratified_sample(meta, args.sample, args.seed)
    print(f"stratified sample: {len(sample)} crops over "
          f"{sample.stratum.nunique()} strata", flush=True)

    s2_index = None
    s2_ipath = args.s2stack_root / "index.parquet"
    if s2_ipath.exists():
        s2_index = pd.read_parquet(s2_ipath).set_index("crop_id")
        print(f"s2stack index found: {len(s2_index)} rows", flush=True)

    synth_metrics, real_metrics, pairs = [], [], []
    mismatch_zone = 0
    n_real_crops = 0
    for i, row in enumerate(sample.itertuples(index=False)):
        png = lr_synth_build.crop_png_path(args.export_root, row)
        if not png.exists():
            continue
        hr = np.asarray(Image.open(png).convert("RGB"))
        # v3: the chain wants the crop's exposure anchor when available
        anchor = None
        if (params.get("exposure", {}).get("mode", "none") != "none"
                and s2_index is not None and row.crop_id in s2_index.index):
            arow = s2_index.loc[row.crop_id]
            apath = args.s2stack_root / "npz" / f"{row.crop_id}.npz"
            if arow.status in ("ok", "degraded") and apath.exists():
                ep = params["exposure"]
                with np.load(apath, allow_pickle=False) as z:
                    anchor = lr_fidelity.exposure_anchor(
                        z, (row.bbox_west, row.bbox_south, row.bbox_east,
                            row.bbox_north), row.crs, q_lo=ep["q_lo"],
                        q_hi=ep["q_hi"], n_q=ep["n_q"])
        lr, m = lr_synth.degrade_full(hr, dict(row._asdict()), params,
                                      anchor=anchor)
        sm = crop_metrics(lr)
        synth_metrics.append(sm)

        if s2_index is not None and row.crop_id in s2_index.index:
            s2row = s2_index.loc[row.crop_id]
            npz_path = args.s2stack_root / "npz" / f"{row.crop_id}.npz"
            if s2row.status in ("ok", "degraded") and npz_path.exists():
                bbox = (row.bbox_west, row.bbox_south,
                        row.bbox_east, row.bbox_north)
                with np.load(npz_path, allow_pickle=False) as z:
                    frames, fvalid = lr_fidelity.s2_burst_to_cond(
                        z, bbox, row.crs)
                    cleanm, land, _ = lr_fidelity.burst_masks_cond(
                        z, bbox, row.crs)
                # radiometric pixel metrics are masked on BOTH sides so the
                # comparison excludes clouds/snow/water everywhere; spectra
                # and edge energy stay full-frame (both sides, symmetric)
                if land.mean() >= 0.1:
                    sm = crop_metrics(lr, valid=land)
                    synth_metrics[-1] = sm
                if "s2_crs" in s2row.index and str(s2row.s2_crs) != m["grid10"]["epsg"]:
                    mismatch_zone += 1
                for fi in range(frames.shape[0]):
                    v = fvalid[fi] & cleanm[fi]
                    if fvalid[fi].mean() < 0.99 or v.mean() < 0.6:
                        continue
                    rm = crop_metrics(frames[fi], valid=v)
                    real_metrics.append(rm)
                if frames.shape[0]:
                    n_real_crops += 1
        if (i + 1) % 25 == 0:
            print(f"{i + 1}/{len(sample)}", flush=True)

    report = {
        "version": lr_synth.VERSION,
        "params_hash": lr_synth.params_hash(params),
        "params_mode": {"harmonisation": params["harmonisation"]["mode"],
                        "noise": params["noise"]["mode"]},
        "n_sample": len(synth_metrics),
        "strata": sample.stratum.value_counts().to_dict(),
        "synth": aggregate(synth_metrics),
    }

    # chain PSF (stages 2-4), per band
    psf = {}
    for c, b in enumerate(BANDS):
        k, fwhm = lr_fidelity.effective_psf(band=c, n_phases=args.psf_phases)
        psf[b] = {"kernel": np.asarray(k).tolist(), "fwhm_m": fwhm,
                  "sigma_hr_px": params["sigma_rgb"][c],
                  "gaussian_fwhm_m": 2.3548 * params["sigma_rgb"][c]}
    report["psf"] = psf

    if real_metrics:
        report["real"] = aggregate(real_metrics)
        report["n_real_frames"] = len(real_metrics)
        report["n_real_crops"] = n_real_crops
        report["zone_mismatch_crops"] = mismatch_zone
        excess = {}
        for b in BANDS:
            s040 = report["synth"][b]["hf040_mean"]
            r040 = report["real"][b]["hf040_mean"]
            excess[b] = {
                "synth_hf040": s040, "real_hf040": r040,
                "excess_ratio": (s040 / r040) if r040 > 0 else None,
                "wasserstein_refl": lr_fidelity.wasserstein1(
                    np.concatenate([m[b]["pixels"] for m in synth_metrics]),
                    np.concatenate([m[b]["pixels"] for m in real_metrics])),
            }
        report["excess_hf_power_above_0p4"] = excess

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report))
    print(f"wrote {args.out}")
    if "excess_hf_power_above_0p4" in report:
        print(json.dumps(report["excess_hf_power_above_0p4"], indent=2))


if __name__ == "__main__":
    main()
