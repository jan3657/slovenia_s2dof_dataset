#!/usr/bin/env python
"""CLI for the lr_synth_v2 sidecar build (core logic: data/sidecars/lr_synth_build.py).

  params  — write degrade_params.json (refuses to overwrite unless --force)
  build   — build one shard of NPZ payloads (one SLURM array task)
  merge   — merge shard indexes into index.parquet + census.json
  verify  — §15 determinism gate: rebuild N crops in-process, compare checksums
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.sidecars import contract, lr_synth, lr_synth_build

DEFAULT_OUT = contract.SIDECAR_ROOT / "lr_synth_v3"
DEFAULT_META = contract.EXPORT_ROOT / "metadata.parquet"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("params")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--harmonisation", type=Path, default=None,
                   help="fitted quantile-map JSON (from lr_synth_fit_harmonisation)")
    p.add_argument("--noise-sigma", type=float, nargs=3, default=None,
                   metavar=("R", "G", "B"))
    p.add_argument("--mtf", type=Path, default=None,
                   help="residual-MTF kernel JSON (from lr_synth_fit_mtf)")
    p.add_argument("--preliminary", action="store_true",
                   help="stages 1-4 only (harmonisation/noise off) — for the "
                        "pilot and fidelity harness, NOT the corpus build")
    p.add_argument("--force", action="store_true")

    b = sub.add_parser("build")
    b.add_argument("--out", type=Path, default=DEFAULT_OUT)
    b.add_argument("--metadata", type=Path, default=DEFAULT_META)
    b.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    b.add_argument("--shard", type=int, required=True)
    b.add_argument("--num-shards", type=int, required=True)
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--s2-root", type=Path, default=None,
                   help="s2stack root for v3 exposure anchors "
                        "(default: <SIDECAR_ROOT>/s2stack_v1 when exposure on)")

    m = sub.add_parser("merge")
    m.add_argument("--out", type=Path, default=DEFAULT_OUT)
    m.add_argument("--metadata", type=Path, default=DEFAULT_META)

    v = sub.add_parser("verify")
    v.add_argument("--out", type=Path, default=DEFAULT_OUT)
    v.add_argument("--metadata", type=Path, default=DEFAULT_META)
    v.add_argument("--export-root", type=Path, default=contract.EXPORT_ROOT)
    v.add_argument("--n", type=int, default=50)
    v.add_argument("--seed", type=int, default=0)

    args = ap.parse_args(argv)

    if args.cmd == "params":
        target = args.out / "degrade_params.json"
        if target.exists() and not args.force:
            sys.exit(f"{target} exists; --force to overwrite (this changes "
                     "params_hash and invalidates every built payload)")
        harmonisation = (json.loads(args.harmonisation.read_text())
                         if args.harmonisation else None)
        if args.preliminary:
            params = lr_synth.make_params(harmonisation_mode="none",
                                          noise_mode="none")
        elif harmonisation is not None and "noise" in harmonisation:
            # the fit JSON carries the noise model (correlated
            # signal-dependent); the map payload is the fit minus that block
            noise = harmonisation["noise"]
            mtf_kernel = (json.loads(args.mtf.read_text())["kernel"]
                          if args.mtf else None)
            params = lr_synth.make_params(
                harmonisation=harmonisation,
                noise_mode=noise["mode"],
                noise_var_a=noise["var_a"], noise_var_b=noise["var_b"],
                mtf_kernel=mtf_kernel)
        else:
            params = lr_synth.make_params(
                harmonisation=harmonisation,
                noise_mode="calibrated_gaussian",
                noise_sigma=args.noise_sigma)
        args.out.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(params, indent=1))
        print(target, lr_synth.params_hash(params))

    elif args.cmd == "build":
        n = lr_synth_build.build_shard(
            args.metadata, args.export_root, args.out,
            shard=args.shard, num_shards=args.num_shards, limit=args.limit,
            s2_root=args.s2_root)
        print(f"shard {args.shard}: {n} rows")

    elif args.cmd == "merge":
        lr_synth_build.merge_index(args.metadata, args.out)

    elif args.cmd == "verify":
        import numpy as np
        import pandas as pd
        params = lr_synth_build.load_params(args.out)
        phash = lr_synth.params_hash(params)
        idx = contract.read_index(args.out / "index.parquet")
        usable = idx[idx.status == "usable"].reset_index(drop=True)
        rng = np.random.default_rng(args.seed)
        pick = usable.iloc[rng.choice(len(usable), size=min(args.n, len(usable)),
                                      replace=False)]
        meta = pd.read_parquet(args.metadata, columns=lr_synth_build.META_COLUMNS)
        meta = meta.set_index("crop_id", drop=False)
        import tempfile
        s2_root = None
        s2_sha = {}
        if params.get("exposure", {}).get("mode", "none") != "none":
            s2_root = contract.SIDECAR_ROOT / "s2stack_v1"
            s2i = pd.read_parquet(s2_root / "index.parquet",
                                  columns=["crop_id", "payload_sha256"])
            s2_sha = dict(zip(s2i.crop_id, s2i.payload_sha256))
        bad = []
        with tempfile.TemporaryDirectory(dir=args.out) as td:
            for _, r in pick.iterrows():
                row = meta.loc[r.crop_id]
                fresh = lr_synth_build.build_one(
                    row, args.export_root, Path(td), params, phash,
                    s2_root=s2_root, s2_sha=s2_sha)
                if fresh["checksum"] != r.checksum:
                    bad.append(r.crop_id)
                print(f"{r.crop_id}: "
                      f"{'OK' if fresh['checksum'] == r.checksum else 'MISMATCH'}",
                      flush=True)
        print(f"determinism: {len(pick) - len(bad)}/{len(pick)} reproduce")
        if bad:
            sys.exit(f"MISMATCHES: {bad}")


if __name__ == "__main__":
    main()
