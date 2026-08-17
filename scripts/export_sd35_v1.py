#!/usr/bin/env python
"""Export the SD3.5L aerial-adaptation dataset V1 from a fetched store.

    python scripts/export_sd35_v1.py --gpus 4
    python scripts/export_sd35_v1.py --limit 200 --out /tmp/somewhere   # smoke

Spec: Sd35l_aerial_dataset_v1.1.md. The export is the HR-only corpus for the
F1 LoRA ladder stage: every QC-pass dedup-survivor crop in the store, each
with the full packaging metadata row INCLUDING the structured concept record
(`ccr_v1`, spec §11). No captions are rendered here - caption rendering is
`semantic_conditioning/semcond/renderer.py`'s job, downstream, off `ccr_v1`.

What it reuses rather than reimplements:

  - the milestone package already carries labels + `ccr_v1` for every crop it
    shipped; those rows are taken verbatim (they are the frozen M1 record),
  - the crops the milestone did NOT select get the same treatment the shipped
    ones got, from the same stage code: `smoke_build.cover_labels` (WorldCover
    windows), `smoke_build.scene_labels` (RemoteCLIP, GPU), `season_table`,
    `build_ccr`, `build_rows` - so the two halves of the output table come off
    one row builder and cannot drift in schema,
  - images are HARDLINKED, not copied: store and export share the ceph
    project filesystem, so 180 GB of PNG costs no new bytes.

Splits: a crop inherits the split of its `split_block_id` as M1 froze it
(verified: no M1 block straddles splits), so the 10 km inter-split buffer is
preserved by construction. Blocks M1 never shipped from go to train.

The scene stage shards across GPUs: the parent spawns one `--scene-worker K`
subprocess per GPU with CUDA_VISIBLE_DEVICES pinned, each labelling a
contiguous slice, because one RemoteCLIP process cannot span devices.
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_STORE = Path("/ceph/projects/e7/jd3099/s2dof/store/pilot50k")
DEFAULT_OUT = Path("/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1")

DATASET_CARD = """\
# SD3.5L Aerial Adaptation Dataset - V1 export

Built by `scripts/export_sd35_v1.py` from the `{store_name}` store against
spec `Sd35l_aerial_dataset_v1.1.md` (frozen). **Private research corpus** -
built under the `private_research` profile (`train_research` rights only),
NOT distributable. See `licences.json` / `attribution.json`.

- {rows} crops, 1024x1024 RGB PNG, canonical 1.0 m GSD (spec §1)
- images are hardlinks into the store; `png_path` in `metadata.parquet`
  resolves relative to this directory
- `ccr_v1` per crop is the structured concept record (spec §11). No captions
  ship here by design: rendering is `semantic_conditioning`'s renderer, so
  captions can change without re-export.
- splits inherit the frozen M1 split of each crop's `split_block_id`
  (10 km buffer preserved); blocks M1 never shipped from are train.
"""


def inherit_splits(pool, m1_meta) -> dict[str, str]:
    """Every crop gets M1's split for its split block; unseen blocks train."""
    block_split = (m1_meta.drop_duplicates("split_block_id")
                   .set_index("split_block_id")["split"].to_dict())
    return {c.crop_id: block_split.get(c.split_block_id, "train") for c in pool}


def align_columns(new_df, m1_df):
    """One schema, M1's column order; refuse to invent or drop a column."""
    missing = set(m1_df.columns) - set(new_df.columns)
    extra = set(new_df.columns) - set(m1_df.columns)
    if missing or extra:
        raise SystemExit(f"schema drift vs M1 metadata: missing={sorted(missing)} "
                         f"extra={sorted(extra)}")
    return new_df[list(m1_df.columns)]


def hardlink_images(rows, store: Path, out: Path) -> dict:
    linked = existing = 0
    for rel in rows:
        src, dst = store / rel, out / rel
        if dst.exists():
            existing += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.link(src, dst)
        linked += 1
    return {"linked": linked, "already_present": existing}


def scene_worker(args) -> int:
    """One GPU's slice: pickles in, scene-label pickle out."""
    work = Path(args.workdir)
    pool = pickle.loads((work / "pool.pkl").read_bytes())
    cover = pickle.loads((work / "cover.pkl").read_bytes())
    shard = [c for i, c in enumerate(pool) if i % args.gpus == args.scene_worker]
    from scripts.smoke_build import scene_labels
    report: dict = {}
    labels, _ = scene_labels(shard, cover, Path(args.store), report,
                             device="cuda")
    (work / f"scene_{args.scene_worker}.pkl").write_bytes(pickle.dumps(labels))
    (work / f"scene_{args.scene_worker}.report.json").write_text(
        json.dumps(report, indent=2, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--gpus", type=int, default=4,
                        help="scene-stage worker processes, one GPU each")
    parser.add_argument("--limit", type=int, default=0,
                        help="cap on UNLABELLED crops to process (0 = all); "
                             "M1 rows always ship in full")
    parser.add_argument("--cover-workers", type=int, default=8)
    parser.add_argument("--scene-worker", type=int, default=None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--workdir", type=Path, default=None,
                        help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.scene_worker is not None:
        return scene_worker(args)

    import pandas as pd
    from data.aerial.corpus.candidate import read_parquet
    from data.aerial.corpus.ccr import build_ccr
    from data.aerial.corpus.package import build_rows
    from data.aerial.corpus.season import season_table
    from scripts.smoke_build import cover_labels

    t0 = time.monotonic()
    report: dict = {"store": str(args.store), "out": str(args.out),
                    "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime())}
    out = args.out
    work = out / "_work"
    work.mkdir(parents=True, exist_ok=True)

    m1_meta = pd.read_parquet(args.store / "private" / "metadata.parquet")
    candidates = read_parquet(args.store / "candidates.parquet")
    pool = sorted((c for c in candidates
                   if c.qc_status == "pass" and c.dedup_survivor),
                  key=lambda c: c.crop_id)
    packaged_ids = set(m1_meta.crop_id)
    todo = [c for c in pool if c.crop_id not in packaged_ids]
    if args.limit:
        todo = todo[:args.limit]
    report["counts"] = {"pool": len(pool), "m1_rows": len(m1_meta),
                        "to_label": len(todo)}
    print(f"pool {len(pool)}: {len(m1_meta)} rows frozen in M1, "
          f"{len(todo)} to label", flush=True)

    rows_new = []
    if todo:
        # --- cover (CPU, windowed WorldCover reads) ---
        print("stage: cover labels", flush=True)
        cover = cover_labels(todo, report, workers=args.cover_workers)

        # --- scene (RemoteCLIP), sharded one process per GPU ---
        print(f"stage: scene labels across {args.gpus} GPU(s)", flush=True)
        t_sc = time.monotonic()
        (work / "pool.pkl").write_bytes(pickle.dumps(todo))
        (work / "cover.pkl").write_bytes(pickle.dumps(cover))
        procs = []
        for k in range(args.gpus):
            env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(k))
            procs.append(subprocess.Popen(
                [sys.executable, __file__, "--scene-worker", str(k),
                 "--gpus", str(args.gpus), "--workdir", str(work),
                 "--store", str(args.store)],
                env=env, stdout=subprocess.DEVNULL))
        failed = [k for k, p in enumerate(procs) if p.wait() != 0]
        if failed:
            raise SystemExit(f"scene worker(s) {failed} failed; their logs are "
                             f"under {work}")
        scene = {}
        for k in range(args.gpus):
            scene.update(pickle.loads((work / f"scene_{k}.pkl").read_bytes()))
        report["scene"] = {"labelled": len(scene), "gpus": args.gpus,
                           "seconds": round(time.monotonic() - t_sc, 1)}

        labelled = [c for c in todo if c.crop_id in scene and c.crop_id in cover]
        dropped = len(todo) - len(labelled)
        if dropped:
            print(f"  {dropped} crop(s) lost a label and are dropped", flush=True)
        report["counts"]["label_dropped"] = dropped

        # --- season, splits, CCR, rows: the packaging path, minus selection ---
        seasons = season_table(labelled)
        splits = inherit_splits(labelled, m1_meta)
        ccr = {c.crop_id: build_ccr(c, cover[c.crop_id], scene[c.crop_id],
                                    seasons[c.crop_id]) for c in labelled}
        rows_new = build_rows(labelled, cover=cover, scene=scene,
                              seasons=seasons,
                              splits={c.crop_id: splits[c.crop_id]
                                      for c in labelled},
                              ccr=ccr)

    # --- one table, M1's rows verbatim, one schema ---
    frames = [m1_meta] + ([align_columns(pd.DataFrame(rows_new), m1_meta)]
                          if rows_new else [])
    meta = (pd.concat(frames, ignore_index=True)
            .sort_values("crop_id").reset_index(drop=True))
    if meta.crop_id.duplicated().any():
        raise SystemExit("duplicate crop_id after merge; M1 rows must be "
                         "disjoint from newly labelled ones")
    out.mkdir(parents=True, exist_ok=True)
    meta.to_parquet(out / "metadata.parquet", index=False)

    print("stage: hardlink images", flush=True)
    report["images"] = hardlink_images(meta.png_path, args.store, out)

    for name in ("licences.json", "attribution.json"):
        (out / name).write_text((args.store / "private" / name).read_text())
    (out / "DATASET_CARD.md").write_text(DATASET_CARD.format(
        store_name=args.store.name, rows=len(meta)))

    report["splits"] = meta.split.value_counts().to_dict()
    report["families"] = meta.family.value_counts().to_dict()
    report["sources"] = meta.source_id.value_counts().to_dict()
    report["rows"] = len(meta)
    report["seconds"] = round(time.monotonic() - t0, 1)
    (out / "export_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n")
    print(f"done: {len(meta)} rows -> {out} in {report['seconds']}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
