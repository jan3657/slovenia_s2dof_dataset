#!/usr/bin/env python
"""Assemble s_core_v3 index.parquet + snapshot manifest, prove the census.

    python scripts/s_core_index.py [--out $VEGA_DATA/sidecars/s_core_v3] \
        [--spot-check 20]

Publishing order matters: ds/loader treats the sidecar as unbuilt until
index.parquet exists at the root, so this runs only after every shard
finished. The census (§15) must account for every export crop_id; the
spot check rebuilds a few usable crops from the store and requires
byte-identical checksums (§15 determinism) before the index is written.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from data.aerial.corpus import osm_local
from data.aerial.corpus.s_core import (
    S_CORE_VERSION, build_config, query_bbox, rasterize_crop, write_npz,
)
from data.sidecars.contract import (
    SIDECAR_ROOT, build_config_hash, census, load_crops, write_index,
)

VEGA_DATA = Path(os.environ.get("VEGA_DATA", "/ceph/hpc/data/s26t09-02-users"))

SOURCE_EXTRACT = {"si_dof": "slovenia", "de_niedersachsen": "germany",
                  "it_fvg": "italy", "nl_pdok": "netherlands",
                  "ch_swisstopo": "switzerland", "es_pnoa": "spain",
                  "nz_linz": "new-zealand", "us_naip": "us"}


def spot_check(index: pd.DataFrame, crops: pd.DataFrame, store: Path,
               n: int) -> int:
    """Rebuild n random usable crops; fail loudly on any checksum drift."""
    usable = index[index.status == "usable"]
    sample = usable.sample(min(n, len(usable)), random_state=20260818)
    by_id = crops.set_index("crop_id")
    drifted = 0
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
        for rec in sample.itertuples(index=False):
            row = by_id.loc[rec.crop_id]
            elements = osm_local.load_elements(query_bbox(row), store=store)
            arr = rasterize_crop(row, elements)
            digest = write_npz(Path(tmp) / "probe.npz", arr)
            if digest != rec.checksum:
                drifted += 1
                print(f"DRIFT {rec.crop_id}: {digest[:12]} != "
                      f"{rec.checksum[:12]}", file=sys.stderr)
    print(f"spot check: {len(sample)} rebuilt, {drifted} drifted")
    return drifted


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=SIDECAR_ROOT / "s_core_v3")
    ap.add_argument("--store", type=Path,
                    default=VEGA_DATA / "corpus" / "osm_store_v2")
    ap.add_argument("--pbf-manifest", type=Path, default=VEGA_DATA / "corpus"
                    / "osm_pbf" / "extracts_manifest.json")
    ap.add_argument("--spot-check", type=int, default=20)
    args = ap.parse_args()

    shards = sorted((args.out / "index_shards").glob("shard_*.parquet"))
    built = pd.concat([pd.read_parquet(p) for p in shards], ignore_index=True)
    if built.crop_id.duplicated().any():
        raise SystemExit("duplicate crop_ids across shards")
    crops = load_crops()

    extracts = json.loads(args.pbf_manifest.read_text())["extracts"]
    snapshot_date = {Path(e["path"]).name.split("-latest")[0]:
                     (e["header_timestamp"] or e["downloaded_utc"])[:10]
                     for e in extracts}

    meta = crops[["crop_id", "source_id", "builtup_frac", "ref_date",
                  "ref_date_is_fallback"]].copy()
    meta["snapshot_region"] = meta.source_id.map(SOURCE_EXTRACT)
    meta["snapshot_date"] = meta.snapshot_region.map(snapshot_date)
    df = built.merge(meta, on="crop_id", how="outer", validate="1:1")

    # every export crop must carry a status even if no shard built it
    unbuilt = df.status.isna()
    df.loc[unbuilt, ["status", "reason", "version", "checksum"]] = \
        ["missing", "not_built", S_CORE_VERSION, ""]
    df.loc[unbuilt, "build_config_hash"] = build_config_hash(build_config())

    df["osm_incomplete"] = ((df.builtup_frac > 0.15)
                            & (df.frac_buildings < 0.03)).astype("int8")
    vintage = []
    for snap, ref, fb in zip(df.snapshot_date, df.ref_date,
                             df.ref_date_is_fallback):
        if fb or pd.isna(snap) or pd.isna(ref):
            vintage.append(None)
        else:
            vintage.append((datetime.date.fromisoformat(snap) - ref).days)
    df["osm_to_hr_vintage_days"] = pd.array(vintage, dtype="Int64")
    df = df.drop(columns=["builtup_frac", "ref_date"])

    rep = census(crops.crop_id, {"s_core_v3": df})
    if not rep["all_accounted"]:
        print(json.dumps(rep, indent=2), file=sys.stderr)
        raise SystemExit("census failed: not every crop accounted for")

    drifted = spot_check(df, crops, args.store, args.spot_check)
    if drifted:
        raise SystemExit(f"{drifted} spot-check crops drifted — "
                         "not publishing index.parquet")

    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                            text=True,
                            cwd=Path(__file__).resolve().parents[1]
                            ).stdout.strip()
    usable = df[df.status == "usable"]
    manifest = {
        "version": S_CORE_VERSION,
        "builder_commit": commit,
        "build_config": build_config(),
        "build_config_hash": build_config_hash(build_config()),
        "store": {"path": str(args.store), "cell_deg": osm_local.CELL_DEG,
                  "cells": "corpus_cells.json regenerated from "
                           "metadata.parquet (scripts/s_core_cells.py)",
                  "ways_only": True,
                  "note": "multipolygon relations are not in the store; "
                          "large relation-mapped water bodies and courtyard "
                          "buildings are absent by construction"},
        "extracts": extracts,
        "source_extract_map": SOURCE_EXTRACT,
        "census": rep,
        "stats": {
            "status_counts": df.status.value_counts().to_dict(),
            "osm_incomplete": int(df.osm_incomplete.sum()),
            "channel_fraction_quantiles": {
                col: {q: round(float(usable[col].quantile(q / 100)), 6)
                      for q in (50, 90, 99)}
                for col in ("frac_buildings", "frac_roads_major",
                            "frac_roads_minor", "frac_railways",
                            "frac_water")},
            "npz_bytes_total": int(usable.npz_bytes.sum()),
            "vintage_days": {
                "min": int(df.osm_to_hr_vintage_days.min()),
                "max": int(df.osm_to_hr_vintage_days.max()),
                "n_null": int(df.osm_to_hr_vintage_days.isna().sum())},
        },
    }
    (args.out / "osm_snapshot_manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str))
    write_index(df, args.out / "index.parquet")
    print(f"published {args.out / 'index.parquet'}: "
          f"{manifest['stats']['status_counts']}, "
          f"osm_incomplete={manifest['stats']['osm_incomplete']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
