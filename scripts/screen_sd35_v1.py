#!/usr/bin/env python
"""Content screening for the SD3.5L export (V1 'best images only' pass).

    python scripts/screen_sd35_v1.py metrics [--workers 16] [--limit 0]
    python scripts/screen_sd35_v1.py flag
    python scripts/screen_sd35_v1.py apply          # after review only

Fetch-time QC (corpus/qc.py) rejects DEFECTS - cloud, haze, seams, borders,
colour failures. It deliberately does not judge CONTENT, so a structurally
empty crop (open water, unbroken canopy, snowfield, bare field) passes it.
V1 of the LoRA corpus wants only structurally rich crops; this screen
measures content per PNG, flags the empty tail, and - after the flagged
samples have been reviewed by a person - drops those rows from
`metadata.parquet` (a metadata-only, reversible operation: hardlinks and
store are untouched, removed rows land in `removed.parquet` with reasons).

Metrics (all on the 1024x1024 export PNG):
  - luma_std        global contrast; ~0 means one flat colour
  - entropy_bits    Shannon entropy of the 256-bin luma histogram
  - sat_frac        fraction of pixels within 3 counts of pure black/white
  - structure_std   std of 32x32 block MEANS - macro layout. Uniform canopy
                    has micro-texture but no layout; a village has both.
  - grad_mean       mean absolute luma gradient - micro-texture
  - dominant_frac   share of the single most common quantised colour (16
                    levels/channel) - catches synthetic flat fills that
                    still carry a little noise

Flag reasons (thresholds are CLI-tunable; defaults set from the measured
distributions and frozen only after the review gallery):
  decode_error      PNG unreadable or wrong shape
  near_blank        luma_std below --near-blank-std
  saturated         sat_frac above --saturated-frac
  uniform_texture   structure_std below --structure-std AND entropy below
                    --uniform-entropy: natural but structurally empty
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

EXPORT = Path("/ceph/hpc/data/s26t09-02-users/sd35_v1")
METRICS = "screen_metrics.parquet"
FLAGS = "screen_flags.parquet"

DEFAULTS = {
    "near_blank_std": 3.0,
    "saturated_frac": 0.97,
    "structure_std": 6.0,
    "uniform_entropy": 5.0,
}


def image_metrics(png: Path) -> dict:
    try:
        from PIL import Image
        with Image.open(png) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
        if rgb.shape != (1024, 1024, 3):
            return {"decode_error": f"shape {rgb.shape}"}
    except Exception as e:                            # noqa: BLE001
        return {"decode_error": f"{type(e).__name__}: {e}"}
    lum = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    hist = np.bincount(lum.astype(np.uint8).ravel(), minlength=256)
    p = hist[hist > 0] / lum.size
    blocks = lum.reshape(32, 32, 32, 32).mean(axis=(1, 3))
    q = (rgb.astype(np.uint16) // 16)
    key = q[..., 0] * 256 + q[..., 1] * 16 + q[..., 2]
    counts = np.bincount(key.ravel(), minlength=4096)
    return {
        "decode_error": None,
        "luma_mean": float(lum.mean()),
        "luma_std": float(lum.std()),
        "entropy_bits": float(-(p * np.log2(p)).sum()),
        "sat_frac": float(((lum <= 3) | (lum >= 252)).mean()),
        "structure_std": float(blocks.std()),
        "grad_mean": float((np.abs(np.diff(lum, axis=0)).mean()
                            + np.abs(np.diff(lum, axis=1)).mean()) / 2),
        "dominant_frac": float(counts.max() / key.size),
    }


def _row(args):
    crop_id, rel, root = args
    return {"crop_id": crop_id, **image_metrics(root / rel)}


def cmd_metrics(args) -> int:
    import pandas as pd
    meta = pd.read_parquet(args.export / "metadata.parquet",
                           columns=["crop_id", "png_path"])
    if args.limit:
        meta = meta.head(args.limit)
    jobs = [(r.crop_id, r.png_path, args.export) for r in meta.itertuples()]
    t0 = time.monotonic()
    rows = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for i, row in enumerate(pool.map(_row, jobs, chunksize=64), 1):
            rows.append(row)
            if i % 5000 == 0:
                print(f"  {i}/{len(jobs)} ({time.monotonic() - t0:.0f}s)",
                      flush=True)
    pd.DataFrame(rows).to_parquet(args.export / METRICS, index=False)
    n_err = sum(1 for r in rows if r.get("decode_error"))
    print(f"metrics for {len(rows)} crops in {time.monotonic() - t0:.0f}s "
          f"({n_err} decode errors) -> {args.export / METRICS}", flush=True)
    return 0


def flag_table(m, args):
    """One boolean column per reason plus the combined verdict."""
    m = m.copy()
    m["f_decode_error"] = m.decode_error.notna()
    m["f_near_blank"] = ~m.f_decode_error & (m.luma_std < args.near_blank_std)
    m["f_saturated"] = ~m.f_decode_error & (m.sat_frac > args.saturated_frac)
    m["f_uniform_texture"] = (~m.f_decode_error
                              & (m.structure_std < args.structure_std)
                              & (m.entropy_bits < args.uniform_entropy))
    reasons = [c for c in m.columns if c.startswith("f_")]
    m["flagged"] = m[reasons].any(axis=1)
    m["reasons"] = m[reasons].apply(
        lambda r: ",".join(c[2:] for c in reasons if r[c]), axis=1)
    return m


def cmd_flag(args) -> int:
    import pandas as pd
    m = pd.read_parquet(args.export / METRICS)
    meta = pd.read_parquet(args.export / "metadata.parquet",
                           columns=["crop_id", "png_path", "family",
                                    "source_id", "split", "quality_score"])
    m = flag_table(m.merge(meta, on="crop_id", validate="1:1"), args)
    m.to_parquet(args.export / FLAGS, index=False)
    n = int(m.flagged.sum())
    print(f"{n} of {len(m)} flagged ({n / len(m):.2%})")
    for reason in ("decode_error", "near_blank", "saturated",
                   "uniform_texture"):
        sub = m[m["f_" + reason]]
        fams = sub.family.value_counts().head(4).to_dict()
        print(f"  {reason:16s} {len(sub):6d}   {fams}")
    print(f"thresholds: {json.dumps(_thresholds(args))}")
    return 0


def cmd_apply(args) -> int:
    """Drop flagged rows from metadata.parquet. Run only after review."""
    import pandas as pd
    flags = pd.read_parquet(args.export / FLAGS)
    if json.loads((args.export / FLAGS.replace(".parquet", ".approved.json"))
                  .read_text())["thresholds"] != _thresholds(args):
        raise SystemExit("approved thresholds differ from --flags; re-run "
                         "`flag` and re-approve, or pass the approved values")
    meta = pd.read_parquet(args.export / "metadata.parquet")
    drop = set(flags[flags.flagged].crop_id)
    removed = meta[meta.crop_id.isin(drop)].merge(
        flags[["crop_id", "reasons"]], on="crop_id")
    kept = meta[~meta.crop_id.isin(drop)]
    removed.to_parquet(args.export / "removed.parquet", index=False)
    kept.to_parquet(args.export / "metadata.parquet", index=False)
    print(f"kept {len(kept)}, removed {len(removed)} "
          f"-> removed.parquet carries their rows and reasons")
    return 0


def _thresholds(args) -> dict:
    return {k: getattr(args, k) for k in DEFAULTS}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["metrics", "flag", "apply"])
    parser.add_argument("--export", type=Path, default=EXPORT)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--limit", type=int, default=0)
    for key, value in DEFAULTS.items():
        parser.add_argument(f"--{key.replace('_', '-')}", type=float,
                            default=value, dest=key)
    args = parser.parse_args()
    return {"metrics": cmd_metrics, "flag": cmd_flag,
            "apply": cmd_apply}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
