#!/usr/bin/env python
"""Fit lr_synth_v2 harmonisation maps + noise σ from s2stack_v1 (spec §4.5-4.6).

TRAIN-split crops only; real S2 burst frames ("near" slots), valid pixels
only, BOA offset applied — brought to the conditioning grid with the shared
operator. Synthetic side is the stage-1..4 chain output on the same crops.

  python scripts/lr_synth_fit_harmonisation.py \
      --crops-per-provider 300 --out reports/lr_synth_v2_harmonisation.json

Then freeze into the build params:
  python scripts/sidecar_lr_synth_build.py params \
      --harmonisation reports/lr_synth_v2_harmonisation.json \
      --noise-sigma <r g b from the fit output>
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

from data.sidecars import contract, lr_fidelity, lr_harmonize, lr_synth, lr_synth_build

MAX_SYNTH_PX_PER_CROP = 8192       # of 128² = 16384
MAX_TARGET_PX_PER_FRAME = 6000


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--metadata", type=Path,
                    default=contract.EXPORT_ROOT / "metadata.parquet")
    ap.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    ap.add_argument("--s2stack-root", type=Path,
                    default=contract.SIDECAR_ROOT / "s2stack_v1")
    ap.add_argument("--crops-per-provider", type=int, default=300)
    ap.add_argument("--seed", type=int, default=20260818)
    ap.add_argument("--n-quantiles", type=int, default=1001)
    ap.add_argument("--n0-pixels", type=float, default=5e6)
    ap.add_argument("--out", type=Path,
                    default=Path("reports/lr_synth_v2_harmonisation.json"))
    args = ap.parse_args(argv)

    ipath = args.s2stack_root / "index.parquet"
    if ipath.exists():
        s2 = pd.read_parquet(ipath)
    else:
        # pre-census fallback (per ds-s2stack agent): results/{crop_id}.json
        # carries {"status": ok|degraded|rejected} before the index exists
        rows = []
        for p in (args.s2stack_root / "results").glob("*.json"):
            try:
                rows.append({"crop_id": p.stem,
                             "status": json.loads(p.read_text())["status"]})
            except Exception:
                continue
        s2 = pd.DataFrame(rows)
        print(f"(no index.parquet yet: assembled {len(s2)} statuses from "
              f"results/)", flush=True)
    s2 = s2[s2.status.isin(["ok", "degraded"])]
    meta = pd.read_parquet(args.metadata,
                           columns=lr_synth_build.META_COLUMNS)
    train = meta[meta.split == "train"]
    joined = train.merge(s2[["crop_id"]], on="crop_id")
    print(f"train crops with usable stacks: {len(joined)} / {len(train)}",
          flush=True)
    if not len(joined):
        sys.exit("no usable train-split s2stack payloads yet")

    rng = np.random.default_rng(args.seed)
    params = lr_synth.make_params(harmonisation_mode="none", noise_mode="none")

    synth_px: dict[str, list] = {}
    target_px: dict[str, list] = {}
    noise_ests = [[], [], []]
    n_noise_pairs = 0
    counts: dict[str, dict] = {}

    for sid, g in joined.groupby("source_id"):
        k = min(args.crops_per_provider, len(g))
        pick = g.iloc[rng.choice(len(g), size=k, replace=False)]
        s_bands = [[], [], []]
        t_bands = [[], [], []]
        used_s = used_t = 0
        for row in pick.itertuples(index=False):
            npz_path = args.s2stack_root / "npz" / f"{row.crop_id}.npz"
            png = lr_synth_build.crop_png_path(args.export_root, row)
            if not npz_path.exists() or not png.exists():
                continue
            bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
            with np.load(npz_path, allow_pickle=False) as z:
                frames, fvalid = lr_fidelity.s2_burst_to_cond(z, bbox, row.crs)
            if not frames.shape[0]:
                continue
            hr = np.asarray(Image.open(png).convert("RGB"))
            lr, _ = lr_synth.degrade_full(hr, row._asdict(), params)
            for c in range(3):
                s_bands[c].append(lr[c].ravel()[::16384 // MAX_SYNTH_PX_PER_CROP])
            used_s += 1
            for fi in range(frames.shape[0]):
                v = fvalid[fi]
                if v.sum() < 1000:
                    continue
                for c in range(3):
                    px = frames[fi][c][v]
                    if len(px) > MAX_TARGET_PX_PER_FRAME:
                        px = px[:: len(px) // MAX_TARGET_PX_PER_FRAME + 1]
                    t_bands[c].append(px)
                used_t += 1
            for fi in range(frames.shape[0] - 1):
                v = fvalid[fi] & fvalid[fi + 1]
                if v.sum() >= 5000:
                    est = lr_harmonize.noise_sigma_from_pair(
                        frames[fi], frames[fi + 1], v)
                    for c in range(3):
                        if est[c] is not None:
                            noise_ests[c].append(est[c])
                    n_noise_pairs += 1
        if s_bands[0]:
            synth_px[sid] = [np.concatenate(b) for b in s_bands]
        if t_bands[0]:
            target_px[sid] = [np.concatenate(b) for b in t_bands]
        counts[sid] = {"crops_sampled": int(k), "crops_used": used_s,
                       "frames_used": used_t}
        print(f"{sid}: {used_s} crops, {used_t} burst frames", flush=True)

    # a provider with no usable stacks still needs a (fully pooled) map:
    # collect its synthetic side from plain train crops so every source_id
    # in the corpus appears in the fit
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
                s_bands[c].append(lr[c].ravel()[::16384 // MAX_SYNTH_PX_PER_CROP])
            used += 1
        if s_bands[0]:
            synth_px[sid] = [np.concatenate(b) for b in s_bands]
        counts[sid] = {"crops_sampled": int(k), "crops_used": used,
                       "frames_used": 0, "no_stacks": True}
        print(f"{sid}: {used} crops (synth only, no usable stacks)", flush=True)

    if not synth_px:
        sys.exit("no synth/target pairs collected")

    fit = lr_harmonize.fit_quantile_maps(
        synth_px, target_px, n_quantiles=args.n_quantiles,
        n0_pixels=args.n0_pixels)
    sigma = lr_harmonize.aggregate_noise_sigma(noise_ests)

    fit["noise_sigma_refl"] = sigma
    fit["n_noise_pairs"] = n_noise_pairs
    fit["fit_inputs"] = {
        "s2stack_index": str(args.s2stack_root / "index.parquet"),
        "crops_per_provider": args.crops_per_provider,
        "seed": args.seed, "split": "train",
        "boa_offset_applied": True, "valid_pixels_only": True,
        "counts": counts,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(fit))
    print(f"wrote {args.out}")
    print("noise sigma (R,G,B):", sigma)
    print(json.dumps(fit["support"], indent=2))


if __name__ == "__main__":
    main()
