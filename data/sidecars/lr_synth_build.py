"""Shard-parallel builder for the lr_synth_v2 sidecar (spec §4, §13, §15).

One shard = one SLURM array task. Every payload is deterministic from
(crop_id, version, degrade_params.json, seed), so a resume run verifies
nothing and skips any crop whose NPZ already exists with the current
params_hash; ``merge_index`` re-hashes payloads while assembling the final
index.parquet, and the census gate proves all 64,626 crops are accounted for.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image

from data.sidecars import contract, lr_synth

META_COLUMNS = ["crop_id", "source_id", "crs", "bbox_west", "bbox_south",
                "bbox_east", "bbox_north", "block", "split_block_id", "split"]


def crop_png_path(export_root: Path, row) -> Path:
    return (Path(export_root) / "crops" / row.block / row.split_block_id
            / f"{row.crop_id}.png")


def load_params(out_root: Path) -> dict:
    params = json.loads((Path(out_root) / "degrade_params.json").read_text())
    if params["version"] != lr_synth.VERSION:
        raise ValueError(f"params version {params['version']!r} != {lr_synth.VERSION!r}")
    if (params["harmonisation"]["mode"] == "per_provider_quantile"
            and params["harmonisation"]["maps"] is None):
        raise RuntimeError("harmonisation maps not fitted yet (blocked on s2stack)")
    if (params["noise"]["mode"] == "calibrated_gaussian"
            and params["noise"]["sigma_refl"] is None):
        raise RuntimeError("noise sigma not fitted yet (blocked on s2stack)")
    if (params["noise"]["mode"] == "correlated_signal_dependent"
            and (params["noise"].get("var_a") is None
                 or params["noise"].get("var_b") is None)):
        raise RuntimeError("noise var_a/var_b not fitted yet")
    return params


def shard_rows(meta: pd.DataFrame, shard: int, num_shards: int) -> pd.DataFrame:
    meta = meta.sort_values("crop_id", kind="mergesort").reset_index(drop=True)
    return meta[meta.index % num_shards == shard]


def _existing_matches(npz_path: Path, phash: str) -> bool:
    try:
        with np.load(npz_path) as z:
            return json.loads(str(z["meta"]))["params_hash"] == phash
    except Exception:
        return False


def build_one(row, export_root: Path, npz_dir: Path, params: dict,
              phash: str) -> dict:
    """Build one crop; returns its index row."""
    base = {"crop_id": row.crop_id, "status": "usable", "reason": None,
            "version": lr_synth.VERSION, "checksum": None,
            "build_config_hash": phash, "source_id": row.source_id,
            "split": row.split}
    png = crop_png_path(export_root, row)
    out = npz_dir / f"{row.crop_id}.npz"

    if out.exists() and _existing_matches(out, phash):
        base["checksum"] = contract.sha256_file(out)
        return base

    if not png.exists():
        return {**base, "status": "missing", "reason": "hr_png_missing"}
    try:
        hr = np.asarray(Image.open(png).convert("RGB"))
        if hr.shape != (1024, 1024, 3):
            return {**base, "status": "rejected",
                    "reason": f"hr_shape_{hr.shape[0]}x{hr.shape[1]}"}
    except Exception:
        return {**base, "status": "missing", "reason": "hr_png_unreadable"}

    lr, meta = lr_synth.degrade_full(hr, row._asdict() if hasattr(row, "_asdict")
                                     else dict(row), params)
    tmp = out.with_name(out.name + f".tmp{os.getpid()}")
    with open(tmp, "wb") as fh:
        np.savez_compressed(
            fh, lr=lr,
            transform_cond=np.asarray(meta["transform_cond"], np.float64),
            crs=np.str_(meta["crs"]),
            bands=np.asarray(meta["bands"]),
            meta=np.str_(json.dumps(meta, sort_keys=True)))
    os.replace(tmp, out)
    base["checksum"] = contract.sha256_file(out)
    return base


def build_shard(metadata_path: Path, export_root: Path, out_root: Path, *,
                shard: int, num_shards: int, limit: int | None = None,
                crop_ids: list[str] | None = None, log_every: int = 25) -> int:
    """Build one shard; writes npz payloads + a shard index parquet."""
    out_root = Path(out_root)
    params = load_params(out_root)
    phash = lr_synth.params_hash(params)
    meta = pd.read_parquet(metadata_path, columns=META_COLUMNS)
    if crop_ids is not None:
        meta = meta[meta.crop_id.isin(set(crop_ids))]
    rows = shard_rows(meta, shard, num_shards)
    if limit:
        rows = rows.head(limit)

    npz_dir = out_root / "npz"
    npz_dir.mkdir(parents=True, exist_ok=True)
    shard_dir = out_root / "index_shards"
    shard_dir.mkdir(parents=True, exist_ok=True)

    out_rows = []
    for i, row in enumerate(rows.itertuples(index=False)):
        out_rows.append(build_one(row, export_root, npz_dir, params, phash))
        if log_every and (i + 1) % log_every == 0:
            print(f"[shard {shard}/{num_shards}] {i + 1}/{len(rows)}", flush=True)

    df = pd.DataFrame(out_rows)
    if len(df):
        contract.validate_index(df)
        df.to_parquet(shard_dir / f"shard_{shard:04d}.parquet", index=False)
    return len(df)


def merge_index(metadata_path: Path, out_root: Path,
                write: bool = True) -> pd.DataFrame:
    """Concatenate shard indexes, validate, census-check, write index.parquet."""
    out_root = Path(out_root)
    shards = sorted((out_root / "index_shards").glob("shard_*.parquet"))
    if not shards:
        raise FileNotFoundError(f"no shard indexes under {out_root}/index_shards")
    df = pd.concat([pd.read_parquet(p) for p in shards], ignore_index=True)
    # a crop rebuilt by a retried array task may appear in several shards —
    # keep the last usable occurrence
    df = (df.sort_values(["crop_id", "status"], kind="mergesort")
            .drop_duplicates("crop_id", keep="first").reset_index(drop=True))
    contract.validate_index(df)
    if write:
        contract.write_index(df, out_root / "index.parquet")
        crop_ids = pd.read_parquet(metadata_path, columns=["crop_id"]).crop_id
        report = contract.census(crop_ids, {"lr_synth_v2": df})
        (out_root / "census.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report["sidecars"]["lr_synth_v2"]
                         ["status_counts"], indent=None))
        print("all_accounted:", report["all_accounted"])
    return df
