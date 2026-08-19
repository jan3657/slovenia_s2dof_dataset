#!/usr/bin/env python
"""Fit lr_synth_v2.1 harmonisation maps + noise model from s2stack_v1 (§4.5-4.6).

TRAIN-split crops only. v2.1 (audit fixes):
- Target pixels are SCL/cloudprob-masked: cloud, shadow, cirrus, snow,
  saturated and water pixels never enter the fit (fix 1).
- The synthetic side is masked by the same crop's majority land mask
  (water/snow excluded on both sides).
- Noise is calibrated from HP-filtered TEMPORAL differences of co-gridded
  burst-frame pairs (static texture cancels exactly, the HP filter removes
  smooth temporal change), aggregated at a low per-bin percentile so the
  estimate approaches the sensor-noise floor; converted by the measured HP
  shrink of the correlated injection field (fix 2). Water stays IN the
  noise mask (flattest anchor) while staying OUT of the radiometric fit.

  python scripts/lr_synth_fit_harmonisation.py \
      --crops-per-provider 300 --out reports/lr_synth_v2.1_harmonisation.json

Then: python scripts/sidecar_lr_synth_build.py params \
      --harmonisation reports/lr_synth_v2.1_harmonisation.json --force
(noise var_a/var_b are read from the fit JSON automatically).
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

from data.sidecars import (cond_grid, contract, lr_fidelity, lr_harmonize,
                           lr_synth, lr_synth_build)

SYNTH_STRIDE = 2                   # every 2nd cond pixel of the land mask
MAX_TARGET_PX_PER_FRAME = 6000
SHRINK_EVERY = 10                  # measure the HP shrink on every 10th crop


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--metadata", type=Path,
                    default=contract.EXPORT_ROOT / "metadata.parquet")
    ap.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    ap.add_argument("--s2stack-root", type=Path,
                    default=contract.SIDECAR_ROOT / "s2stack_v1")
    ap.add_argument("--crops-per-provider", type=int, default=300)
    ap.add_argument("--seed", type=int, default=20260819)
    ap.add_argument("--n-quantiles", type=int, default=1001)
    ap.add_argument("--n0-pixels", type=float, default=5e6)
    ap.add_argument("--cloudprob-max", type=int, default=30)
    ap.add_argument("--noise-percentile", type=float, default=5.0,
                    help="per-bin percentile across frame pairs; low = "
                         "noise-floor-seeking (temporal micro-change is "
                         "content, not sensor noise)")
    ap.add_argument("--mtf", type=Path, default=None,
                    help="residual-MTF kernel JSON — REQUIRED for a v3 fit "
                         "so the maps see the kernel-filtered distribution")
    ap.add_argument("--out", type=Path,
                    default=Path("reports/lr_synth_v3_harmonisation.json"))
    args = ap.parse_args(argv)

    s2 = pd.read_parquet(args.s2stack_root / "index.parquet")
    s2 = s2[s2.status.isin(["ok", "degraded"])]
    meta = pd.read_parquet(args.metadata, columns=lr_synth_build.META_COLUMNS)
    train = meta[meta.split == "train"]
    joined = train.merge(s2[["crop_id"]], on="crop_id")
    print(f"train crops with usable stacks: {len(joined)} / {len(train)}",
          flush=True)
    if not len(joined):
        sys.exit("no usable train-split s2stack payloads yet")

    rng = np.random.default_rng(args.seed)
    mtf_kernel = (json.loads(args.mtf.read_text())["kernel"]
                  if args.mtf else None)
    params = lr_synth.make_params(harmonisation_mode="none", noise_mode="none",
                                  exposure_mode="none", mtf_kernel=mtf_kernel)

    synth_px: dict[str, list] = {}
    target_px: dict[str, list] = {}
    noise_profiles = []
    shrinks = []
    counts: dict[str, dict] = {}
    masked_frac = []

    for sid, g in joined.groupby("source_id"):
        k = min(args.crops_per_provider, len(g))
        pick = g.iloc[rng.choice(len(g), size=k, replace=False)]
        s_bands = [[], [], []]
        t_bands = [[], [], []]
        used_s = used_t = 0
        for ci, row in enumerate(pick.itertuples(index=False)):
            npz_path = args.s2stack_root / "npz" / f"{row.crop_id}.npz"
            png = lr_synth_build.crop_png_path(args.export_root, row)
            if not npz_path.exists() or not png.exists():
                continue
            bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
            with np.load(npz_path, allow_pickle=False) as z:
                frames, fvalid = lr_fidelity.s2_burst_to_cond(z, bbox, row.crs)
                cleanm, land, clean_any = lr_fidelity.burst_masks_cond(
                    z, bbox, row.crs, cloudprob_max=args.cloudprob_max)
            if not frames.shape[0] or land.sum() < 2000:
                continue
            hr = np.asarray(Image.open(png).convert("RGB"))
            lr, _ = lr_synth.degrade_full(hr, row._asdict(), params)
            for c in range(3):
                s_bands[c].append(lr[c][land][::SYNTH_STRIDE])
            used_s += 1
            for fi in range(frames.shape[0]):
                v = fvalid[fi] & cleanm[fi]
                masked_frac.append(1.0 - v.sum() / max(fvalid[fi].sum(), 1))
                if v.sum() < 1000:
                    continue
                for c in range(3):
                    px = frames[fi][c][v]
                    if len(px) > MAX_TARGET_PX_PER_FRAME:
                        px = px[:: len(px) // MAX_TARGET_PX_PER_FRAME + 1]
                    t_bands[c].append(px)
                used_t += 1
            for fi in range(frames.shape[0] - 1):
                vn = (fvalid[fi] & fvalid[fi + 1]
                      & clean_any[fi] & clean_any[fi + 1])
                if vn.sum() >= 2000:
                    noise_profiles.append(lr_harmonize.hp_pair_var_profile(
                        frames[fi], frames[fi + 1], vn))
            if ci % SHRINK_EVERY == 0:
                epsg10, t10, shape10 = cond_grid.s2_utm_grid_for_bbox(
                    bbox, row.crs)
                eps = np.random.default_rng(1000 + ci).normal(
                    0.0, 1.0, shape10).astype(np.float32)
                t_cond = cond_grid.conditioning_transform(bbox[0], bbox[3])
                w, _ = cond_grid.resample_bilinear(
                    eps, t10, t_cond, src_crs=epsg10, dst_crs=row.crs,
                    dst_shape=(128, 128))
                sd = float(w.std())
                if sd > 0:
                    shrinks.append(
                        lr_harmonize.hp_shrink_of_unit_field(w / sd))
        if s_bands[0]:
            synth_px[sid] = [np.concatenate(b) for b in s_bands]
        if t_bands[0]:
            target_px[sid] = [np.concatenate(b) for b in t_bands]
        counts[sid] = {"crops_sampled": int(k), "crops_used": used_s,
                       "frames_used": used_t}
        print(f"{sid}: {used_s} crops, {used_t} clean burst frames", flush=True)

    # providers with no usable stacks still get a (fully pooled) map
    for sid, g in train.groupby("source_id"):
        if sid in synth_px:
            continue
        k = min(args.crops_per_provider, len(g))
        pick = g.iloc[rng.choice(len(g), size=k, replace=False)]
        s_bands = [[], [], []]
        used = 0
        for row in pick.itertuples(index=False):
            png = lr_synth_build.crop_png_path(args.export_root, row)
            if not png.exists():
                continue
            hr = np.asarray(Image.open(png).convert("RGB"))
            lr, _ = lr_synth.degrade_full(hr, row._asdict(), params)
            for c in range(3):
                s_bands[c].append(lr[c].ravel()[::SYNTH_STRIDE * 8])
            used += 1
        if s_bands[0]:
            synth_px[sid] = [np.concatenate(b) for b in s_bands]
        counts[sid] = {"crops_sampled": int(k), "crops_used": used,
                       "frames_used": 0, "no_stacks": True}
        print(f"{sid}: {used} crops (synth only, no usable stacks)", flush=True)

    if not synth_px or not target_px:
        sys.exit("no synth/target pixels collected")

    fit = lr_harmonize.fit_quantile_maps(
        synth_px, target_px, n_quantiles=args.n_quantiles,
        n0_pixels=args.n0_pixels)

    a_hp, b_hp = lr_harmonize.fit_signal_dependent_noise(
        noise_profiles, agg_percentile=args.noise_percentile)
    c = float(np.mean(shrinks))
    fit["noise"] = {
        "mode": "correlated_signal_dependent",
        "var_a": [v / (c * c) for v in a_hp],
        "var_b": [v / (c * c) for v in b_hp],
        "hp_var_a": a_hp, "hp_var_b": b_hp, "hp_shrink_c": c,
        "estimator": "hp_pair_temporal_diff",
        "agg_percentile": args.noise_percentile,
        "n_profiles": len(noise_profiles),
        "bin_edges": list(lr_harmonize.NOISE_BIN_EDGES),
    }
    fit["fit_inputs"] = {
        "s2stack_index": str(args.s2stack_root / "index.parquet"),
        "crops_per_provider": args.crops_per_provider,
        "seed": args.seed, "split": "train",
        "boa_offset_applied": True,
        "scl_cloudprob_masked": True,
        "cloudprob_max": args.cloudprob_max,
        "water_snow_excluded_both_sides": True,
        "mtf_kernel_active": mtf_kernel is not None,
        "mean_masked_frame_fraction": float(np.mean(masked_frac)),
        "counts": counts,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(fit))
    print(f"wrote {args.out}")
    print("noise var_a:", fit["noise"]["var_a"])
    print("noise var_b:", fit["noise"]["var_b"])
    print("hp shrink c:", c, "| mean masked fraction:",
          round(fit["fit_inputs"]["mean_masked_frame_fraction"], 4))
    print(json.dumps(fit["support"], indent=2))


if __name__ == "__main__":
    main()
