#!/usr/bin/env python
"""Visual audit of lr_synth_v2 against real S2 burst frames.

Renders contact sheets (HR | synth LR | real median | nearest real frame |
synth-real diff | zoomed detail synth/real) for a stratified + targeted crop
selection, and a per-provider / per-cover metrics JSON. Outputs land in
--out-dir; sheets are meant for eyeball review.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from PIL import Image, ImageDraw

from data.sidecars import contract, lr_fidelity, lr_synth_build

S2ROOT = contract.SIDECAR_ROOT / "s2stack_v1"
LRROOT = contract.SIDECAR_ROOT / "lr_synth_v2"

PANEL = 256
REFL_MAX = 0.30


def to_display(refl_chw, lo=0.0, hi=REFL_MAX):
    """Reflectance [3,H,W] -> uint8 HWC display with fixed stretch + gamma."""
    x = np.clip((np.asarray(refl_chw, np.float32) - lo) / (hi - lo), 0, 1)
    x = np.power(x, 1 / 2.2)
    return (x.transpose(1, 2, 0) * 255).astype(np.uint8)


def diff_display(d_chw, scale=0.05):
    """Mean-band difference -> blue/white/red diverging image."""
    d = np.asarray(d_chw, np.float32).mean(axis=0)
    t = np.clip(d / scale, -1, 1)
    r = np.where(t > 0, 1.0, 1.0 + t)
    b = np.where(t < 0, 1.0, 1.0 - t)
    g = 1.0 - np.abs(t) * 0.85
    img = np.stack([r, g, b], axis=-1)
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def upscale(img_hwc, size=PANEL):
    return np.asarray(Image.fromarray(img_hwc).resize((size, size),
                                                      Image.NEAREST))


def load_crop(row):
    """Return dict of panels for one crop, or None."""
    lr_p = LRROOT / "npz" / f"{row.crop_id}.npz"
    s2_p = S2ROOT / "npz" / f"{row.crop_id}.npz"
    hr_p = lr_synth_build.crop_png_path(contract.EXPORT_ROOT, row)
    if not (lr_p.exists() and s2_p.exists() and hr_p.exists()):
        return None
    with np.load(lr_p) as z:
        lr = z["lr"]
    bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
    with np.load(s2_p, allow_pickle=False) as z:
        days = np.asarray(z["days_from_reference"])
        slot = np.asarray(z["slot_type"]).astype(str)
        fval = np.asarray(z["frame_valid"]).astype(bool)
        frames, valid = lr_fidelity.s2_burst_to_cond(z, bbox, row.crs)
    if not frames.shape[0]:
        return None
    # index of nearest-in-time valid burst frame among the returned ones
    burst_idx = [i for i in range(len(slot)) if slot[i] == "near" and fval[i]]
    order = np.argsort([abs(days[i]) for i in burst_idx])
    nearest = frames[order[0]]
    vall = valid.all(axis=0)
    median = np.median(np.where(valid[:, None], frames, np.nan), axis=0)
    median = np.nan_to_num(median, nan=0.0)
    hr = np.asarray(Image.open(hr_p).convert("RGB").resize((PANEL, PANEL),
                                                           Image.LANCZOS))
    return {"hr": hr, "lr": lr, "median": median.astype(np.float32),
            "nearest": nearest, "valid": vall,
            "nearest_days": int(abs(days[burst_idx[order[0]]])),
            "n_frames": frames.shape[0]}


def crop_row_panels(d):
    z = 32  # zoom window (center), shown at 8x
    zs = slice(48, 80)
    panels = [
        d["hr"],
        upscale(to_display(d["lr"])),
        upscale(to_display(d["median"])),
        upscale(to_display(d["nearest"])),
        upscale(diff_display(d["lr"] - d["median"])),
        upscale(np.concatenate([
            to_display(d["lr"][:, zs, zs]),
            np.full((z, 2, 3), 255, np.uint8),
            to_display(d["nearest"][:, zs, zs])], axis=1), size=PANEL),
    ]
    return panels


HEADERS = ["HR 1m", "synth LR", "real median", "real nearest", "diff x20",
           "zoom synth|real"]


def make_sheet(rows, labels, out_path):
    pad, head = 6, 40
    W = len(HEADERS) * (PANEL + pad) + pad
    H = head + len(rows) * (PANEL + pad + 18)
    sheet = Image.new("RGB", (W, H), (18, 18, 18))
    dr = ImageDraw.Draw(sheet)
    for j, h in enumerate(HEADERS):
        dr.text((pad + j * (PANEL + pad) + 4, 12), h, fill=(230, 230, 230))
    y = head
    for panels, lab in zip(rows, labels):
        dr.text((pad + 2, y + PANEL + 3), lab, fill=(200, 200, 200))
        for j, p in enumerate(panels):
            im = Image.fromarray(p)
            if im.size != (PANEL, PANEL):
                im = im.resize((PANEL, PANEL), Image.NEAREST)
            sheet.paste(im, (pad + j * (PANEL + pad), y))
        y += PANEL + pad + 18
    sheet.save(out_path)
    print("wrote", out_path)


def pick_crops(meta, s2, rng):
    m = meta.copy()
    cov = m.cover_proportions.map(json.loads)
    m["builtup"] = cov.map(lambda d: d.get("built_up", 0.0))
    m["water"] = cov.map(lambda d: d.get("permanent_water", 0.0))
    m["snow"] = cov.map(lambda d: d.get("snow_and_ice", 0.0))
    m["cropl"] = cov.map(lambda d: d.get("cropland", 0.0))
    m = m.merge(s2[s2.status == "ok"][["crop_id"]], on="crop_id")
    sel = []

    def take(df, n, tag):
        df = df[~df.crop_id.isin({r[0].crop_id for r in sel})]
        if not len(df):
            return
        k = min(n, len(df))
        for _, r in df.iloc[rng.choice(len(df), k, replace=False)].iterrows():
            sel.append((r, tag))

    for sid, g in m.groupby("source_id"):
        take(g[g.builtup > 0.25], 1, f"{sid}/urban")
        take(g[g.builtup < 0.05], 1, f"{sid}/rural")
    take(m[m.water > 0.3], 3, "water")
    take(m[m.snow > 0.05], 2, "snow")
    take(m.sort_values("builtup").tail(200), 2, "dense-urban")
    take(m[m.cropl > 0.7], 2, "cropland")
    return sel


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--per-sheet", type=int, default=5)
    args = ap.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    meta = pd.read_parquet(contract.EXPORT_ROOT / "metadata.parquet",
                           columns=lr_synth_build.META_COLUMNS
                           + ["cover_proportions"])
    s2 = pd.read_parquet(S2ROOT / "index.parquet")
    rng = np.random.default_rng(args.seed)
    picks = pick_crops(meta, s2, rng)
    print(f"{len(picks)} crops selected")

    rows, labels, metrics = [], [], []
    sheet_i = 0
    for r, tag in picks:
        d = load_crop(r)
        if d is None:
            continue
        rows.append(crop_row_panels(d))
        labels.append(f"{tag} | {r.crop_id[:48]} | nearest ±{d['nearest_days']}d"
                      f" | {d['n_frames']}fr")
        v = d["valid"]
        for b in range(3):
            metrics.append({
                "crop_id": r.crop_id, "tag": tag, "band": "RGB"[b],
                "source_id": r.source_id,
                "synth_mean": float(d["lr"][b][v].mean()),
                "real_mean": float(d["median"][b][v].mean()),
                "synth_p99": float(np.quantile(d["lr"][b][v], 0.99)),
                "real_p99": float(np.quantile(d["median"][b][v], 0.99)),
                "mad": float(np.abs(d["lr"][b][v] - d["median"][b][v]).mean()),
            })
        if len(rows) == args.per_sheet:
            make_sheet(rows, labels, args.out_dir / f"sheet_{sheet_i:02d}.png")
            rows, labels = [], []
            sheet_i += 1
    if rows:
        make_sheet(rows, labels, args.out_dir / f"sheet_{sheet_i:02d}.png")
    pd.DataFrame(metrics).to_json(args.out_dir / "per_crop_metrics.json",
                                  orient="records")
    print("done")


if __name__ == "__main__":
    main()
