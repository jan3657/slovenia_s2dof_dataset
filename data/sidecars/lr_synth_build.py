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

from data.sidecars import contract, lr_fidelity, lr_synth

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


def load_anchor(row, params: dict, s2_root: Path | None, s2_sha: dict):
    """v3 per-crop exposure anchor from the crop's s2stack payload."""
    if (s2_root is None
            or params.get("exposure", {}).get("mode", "none") == "none"):
        return None
    npz_path = Path(s2_root) / "npz" / f"{row.crop_id}.npz"
    if not npz_path.exists():
        return None
    ep = params["exposure"]
    bbox = (row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north)
    with np.load(npz_path, allow_pickle=False) as z:
        return lr_fidelity.exposure_anchor(
            z, bbox, row.crs, q_lo=ep["q_lo"], q_hi=ep["q_hi"],
            n_q=ep["n_q"], payload_sha256=s2_sha.get(row.crop_id))


def build_one(row, export_root: Path, npz_dir: Path, params: dict,
              phash: str, s2_root: Path | None = None,
              s2_sha: dict | None = None) -> dict:
    """Build one crop; returns its index row."""
    base = {"crop_id": row.crop_id, "status": "usable", "reason": None,
            "version": lr_synth.VERSION, "checksum": None,
            "build_config_hash": phash, "source_id": row.source_id,
            "split": row.split, "exposure_mode": None,
            "exp_gain_r": None, "exp_gain_g": None, "exp_gain_b": None,
            "s2_anchor_sha256": None}
    png = crop_png_path(export_root, row)
    out = npz_dir / f"{row.crop_id}.npz"

    if out.exists() and _existing_matches(out, phash):
        base["checksum"] = contract.sha256_file(out)
        try:
            with np.load(out) as z:
                m = json.loads(str(z["meta"]))
            base["exposure_mode"] = m.get("exposure", {}).get("mode")
            g = m.get("exposure", {}).get("gain")
            if g:
                base.update(exp_gain_r=g[0], exp_gain_g=g[1], exp_gain_b=g[2])
            base["s2_anchor_sha256"] = m.get("s2_anchor_sha256")
        except Exception:
            pass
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

    anchor = load_anchor(row, params, s2_root, s2_sha or {})
    lr, meta = lr_synth.degrade_full(hr, row._asdict() if hasattr(row, "_asdict")
                                     else dict(row), params, anchor=anchor)
    base["exposure_mode"] = meta["exposure"]["mode"]
    if meta["exposure"]["gain"]:
        base.update(exp_gain_r=meta["exposure"]["gain"][0],
                    exp_gain_g=meta["exposure"]["gain"][1],
                    exp_gain_b=meta["exposure"]["gain"][2])
    base["s2_anchor_sha256"] = meta["s2_anchor_sha256"]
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
                crop_ids: list[str] | None = None, log_every: int = 25,
                s2_root: Path | None = None) -> int:
    """Build one shard; writes npz payloads + a shard index parquet."""
    out_root = Path(out_root)
    params = load_params(out_root)
    phash = lr_synth.params_hash(params)
    s2_sha: dict = {}
    if (s2_root is None
            and params.get("exposure", {}).get("mode", "none") != "none"):
        s2_root = contract.SIDECAR_ROOT / "s2stack_v1"
    if s2_root is not None and (Path(s2_root) / "index.parquet").exists():
        s2i = pd.read_parquet(Path(s2_root) / "index.parquet",
                              columns=["crop_id", "payload_sha256"])
        s2_sha = dict(zip(s2i.crop_id, s2i.payload_sha256))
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
        out_rows.append(build_one(row, export_root, npz_dir, params, phash,
                                  s2_root=s2_root, s2_sha=s2_sha))
        if log_every and (i + 1) % log_every == 0:
            print(f"[shard {shard}/{num_shards}] {i + 1}/{len(rows)}", flush=True)

    df = pd.DataFrame(out_rows)
    if len(df):
        contract.validate_index(df)
        df.to_parquet(shard_dir / f"shard_{shard:04d}.parquet", index=False)
    return len(df)


def merge_index(metadata_path: Path, out_root: Path,
                write: bool = True, name: str | None = None) -> pd.DataFrame:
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
        name = name or Path(out_root).name
        report = contract.census(crop_ids, {name: df})
        (out_root / "census.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report["sidecars"][name]["status_counts"],
                         indent=None))
        print("all_accounted:", report["all_accounted"])
    return df
