#!/usr/bin/env python
"""Checkpointed, network-free continuation of a fetched corpus (V2.3 §4.1).

    python scripts/continue_from_disk.py --out /path/to/corpus \\
        --g1-option c --limit 50000 [--stop-after STAGE] [--skip-scene]

NOT `--resume-fetched`. That path re-enters the network stage over the whole
pool, refuses without `--allow-incomplete` while any entry is unfetched, and
would retry fetches from a machine that may lack egress. This entrypoint
rebuilds every record from the per-crop sidecars (`fetch.load_records`, no
network; the full parse is >13 min on cephfs at 48k - budget it) and runs

    qc -> dedup -> label (cover + scene + season) -> split -> allocate
       -> package

with a STAGE CHECKPOINT after each stage, under `<out>/continuation/`:

    qc_candidates.parquet, dedup_survivors.parquet, cover_labels.parquet,
    scene_labels.parquet, splits.parquet, allocation.parquet

Stage-skip semantics, defined: a stage is complete iff its parquet exists AND
its row appears in `continuation/state.json`. The state row is written
atomically (temp + `os.replace`) only AFTER its table lands, and the tables
themselves are written temp+rename - so a crash between the two leaves a
table with no row, which re-runs, never a row with no table. Today the whole
chain is one ~13 h in-memory transaction that a single unreadable PNG
detonates with zero partial output (`_qc_one` is now total for exactly that
reason; see `ingest.py`).

`state.json` records the corpus snapshot sha256 - defined as sha256 over the
sorted list of matched-pair relative paths plus the sha256 of `pool.json` -
and the script REFUSES to run against a corpus whose snapshot differs
(re-audit first, §3). It also refuses to start at all while
`flock -n <out>/.fetch.lock` fails: that lock is what
`scripts/fetch_on_login_node.sh` holds while a fetch is live, and a
continuation racing a fetch would checkpoint a moving corpus.

The allocate stage takes the G1 ruling explicitly: `--g1-option c` (the
ratified default) maps to `allocate(cap_mode="realized")`, `a` to the nominal
code-as-is semantics; `b` and `d` were considered and not implemented (§4.8:
southern-hostage and smoke-only respectively). Option and limit are recorded
into state, and a completed allocation under one ruling refuses a rerun under
another.

Scene labelling needs the RemoteCLIP checkpoint. `HF_HUB_OFFLINE=1` is set
before anything imports huggingface_hub, so the stage loads from the
pre-warmed HF cache or FAILS with a message saying to warm it - egress is
never assumed here. `--skip-scene` proceeds with scene labels absent
(captions do not need them; `captions_v2.SCENE_RENDERING_ENABLED` is False):
split and allocate then group crops by the FIRST cover-admissible family
(`label_scene.admissible_families`, the measured half of D5, no encoder),
which is recorded in their state rows, and packaging refuses until the scene
stage has genuinely run.
"""
from __future__ import annotations

import argparse
import dataclasses
import fcntl
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONTINUATION_DIRNAME = "continuation"
STATE_FILENAME = "state.json"
FETCH_LOCK_FILENAME = ".fetch.lock"

# The §4.1 checkpoint tables, in stage order. `scene` has no entry while
# --skip-scene is in force and `package`'s output is the release directory,
# not a table.
STAGES = ("qc", "dedup", "cover", "scene", "split", "allocate", "package")
STAGE_TABLES = {
    "qc": "qc_candidates.parquet",
    "dedup": "dedup_survivors.parquet",
    "cover": "cover_labels.parquet",
    "scene": "scene_labels.parquet",
    "split": "splits.parquet",
    "allocate": "allocation.parquet",
}
# --stop-after accepts "label" for the end of the labelling stage (§4.1 names
# the stage "label"); it is the scene checkpoint, cover having its own.
STOP_CHOICES = ("qc", "dedup", "cover", "label", "scene", "split", "allocate",
                "package")

G1_CAP_MODES = {"a": "nominal", "c": "realized"}
G1_REFUSED = {
    "b": "G1-b (strict proportional shares) was rejected as southern-hostage "
         "(V2.3 §4.8); it has no allocator implementation",
    "d": "G1-d (no cap) is an engineering-smoke population, never an adopted "
         "corpus (V2.3 §4.8); run G1-a if you truly want nominal shares",
}

COVER_ONLY_MODEL_ID = "cover-only/scene-skipped"


# --- snapshot, lock, state ---------------------------------------------------
def corpus_snapshot_sha256(out_root: Path) -> str:
    """sha256 over the sorted matched-pair relative paths + pool.json sha256.

    A matched pair is a `<crop_id>.png` under `crops/` with its `<crop_id>
    .json` sidecar beside it - the same pairing invariant the A1 audit checks.
    Paths only, deliberately: hashing 48k file BODIES is a multi-hour cephfs
    read, while the failure this guards against - a fetch adding or retiring
    crops under a half-finished continuation - is visible in the path set and
    in `pool.json`, whose bytes are cheap and are hashed whole.
    """
    crops = out_root / "crops"
    pairs: list[str] = []
    if crops.exists():
        for sidecar in crops.rglob("*.json"):
            if sidecar.name.endswith(".reject.json"):
                continue
            png = sidecar.with_suffix(".png")
            if png.exists():
                pairs.append(png.relative_to(out_root).as_posix())
    digest = hashlib.sha256()
    for rel in sorted(pairs):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\n")
    from data.aerial.corpus.ingest import POOL_FILENAME

    pool = out_root / POOL_FILENAME
    pool_sha = hashlib.sha256(pool.read_bytes()).hexdigest() if pool.exists() else ""
    digest.update(pool_sha.encode("utf-8"))
    return digest.hexdigest()


def hold_fetch_lock(out_root: Path) -> int:
    """Take `<out>/.fetch.lock` non-blocking, or refuse to start.

    The same lock `scripts/fetch_on_login_node.sh` flocks for the life of a
    fetch. Held (fd returned, closed by the caller at exit) rather than
    probed-and-released, so a fetch started mid-continuation is refused by
    the same mechanism in the other direction.
    """
    path = out_root / FETCH_LOCK_FILENAME
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SystemExit(
            f"refusing to start: flock -n {path} failed, so a fetch is live "
            f"over this corpus. A continuation would checkpoint a moving "
            f"snapshot; wait for the fetch to finish (or release the lock) "
            f"and re-run.")
    return fd


def _atomic_write_text(path: Path, text: str) -> None:
    """temp + os.replace in the destination directory, per §4.1."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_state(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def write_state(state: dict, path: Path) -> None:
    _atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True,
                                        default=str) + "\n")


# --- checkpoint tables -------------------------------------------------------
def _write_table(table, path: Path) -> None:
    import pyarrow.parquet as pq

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, path)


def write_cover_labels(labels: Mapping, path: Path) -> None:
    import pyarrow as pa

    schema = pa.schema([("crop_id", pa.string()), ("proportions", pa.string()),
                        ("entropy_bits", pa.float64()),
                        ("is_transition", pa.bool_()),
                        ("covered_fraction", pa.float64()),
                        ("worldcover_version", pa.string()),
                        ("worldcover_keys", pa.string()),
                        ("usable", pa.bool_())])
    rows = [{"crop_id": cid, "proportions": json.dumps(list(v.proportions)),
             "entropy_bits": v.entropy_bits, "is_transition": v.is_transition,
             "covered_fraction": v.covered_fraction,
             "worldcover_version": v.worldcover_version,
             "worldcover_keys": json.dumps(list(v.worldcover_keys)),
             "usable": v.usable}
            for cid, v in sorted(labels.items())]
    _write_table(pa.Table.from_pylist(rows, schema=schema), path)


def read_cover_labels(path: Path) -> dict:
    import pyarrow.parquet as pq

    from data.aerial.corpus.label_cover import CoverLabel

    out = {}
    for row in pq.read_table(path).to_pylist():
        out[row["crop_id"]] = CoverLabel(
            crop_id=row["crop_id"],
            proportions=tuple((k, v) for k, v in json.loads(row["proportions"])),
            entropy_bits=row["entropy_bits"],
            is_transition=row["is_transition"],
            covered_fraction=row["covered_fraction"],
            worldcover_version=row["worldcover_version"],
            worldcover_keys=tuple(json.loads(row["worldcover_keys"])),
            usable=row["usable"])
    return out


def write_scene_labels(labels: Mapping, path: Path) -> None:
    import pyarrow as pa

    schema = pa.schema([("crop_id", pa.string()),
                        ("primary_family", pa.string()),
                        ("disputed", pa.bool_()),
                        ("dispute_reason", pa.string()),
                        ("top1_family", pa.string()),
                        ("top1_posterior", pa.float64()),
                        ("posterior", pa.string()),
                        ("secondary_families", pa.string()),
                        ("model_id", pa.string()),
                        ("table_version", pa.string()),
                        ("admissible_families", pa.string()),
                        ("encoder_top1_family", pa.string()),
                        ("encoder_top1_posterior", pa.float64())])
    rows = [{"crop_id": cid, "primary_family": v.primary_family,
             "disputed": v.disputed, "dispute_reason": v.dispute_reason,
             "top1_family": v.top1_family, "top1_posterior": v.top1_posterior,
             "posterior": json.dumps(list(v.posterior)),
             "secondary_families": json.dumps(list(v.secondary_families)),
             "model_id": v.model_id, "table_version": v.table_version,
             "admissible_families": json.dumps(list(v.admissible_families)),
             "encoder_top1_family": v.encoder_top1_family,
             "encoder_top1_posterior": v.encoder_top1_posterior}
            for cid, v in sorted(labels.items())]
    _write_table(pa.Table.from_pylist(rows, schema=schema), path)


def read_scene_labels(path: Path) -> dict:
    import pyarrow.parquet as pq

    from data.aerial.corpus.label_scene import SceneLabel

    out = {}
    for row in pq.read_table(path).to_pylist():
        out[row["crop_id"]] = SceneLabel(
            crop_id=row["crop_id"], primary_family=row["primary_family"],
            disputed=row["disputed"], dispute_reason=row["dispute_reason"],
            top1_family=row["top1_family"],
            top1_posterior=row["top1_posterior"],
            posterior=tuple((k, v) for k, v in json.loads(row["posterior"])),
            secondary_families=tuple(json.loads(row["secondary_families"])),
            model_id=row["model_id"], table_version=row["table_version"],
            admissible_families=tuple(json.loads(row["admissible_families"])),
            encoder_top1_family=row["encoder_top1_family"],
            encoder_top1_posterior=row["encoder_top1_posterior"])
    return out


def write_splits(assignment: Mapping[str, str], path: Path) -> None:
    import pyarrow as pa

    schema = pa.schema([("crop_id", pa.string()), ("split", pa.string())])
    rows = [{"crop_id": cid, "split": split}
            for cid, split in sorted(assignment.items())]
    _write_table(pa.Table.from_pylist(rows, schema=schema), path)


def read_splits(path: Path) -> dict[str, str]:
    import pyarrow.parquet as pq

    return {row["crop_id"]: row["split"]
            for row in pq.read_table(path).to_pylist()}


def write_allocation(alloc, path: Path) -> None:
    import pyarrow as pa

    schema = pa.schema([("crop_id", pa.string()), ("block", pa.string()),
                        ("family", pa.string())])
    rows = sorted(({"crop_id": cid, "block": block, "family": family}
                   for (block, family), ids in alloc.by_cell.items()
                   for cid in ids), key=lambda r: r["crop_id"])
    _write_table(pa.Table.from_pylist(rows, schema=schema), path)


def read_allocation(path: Path) -> tuple[str, ...]:
    import pyarrow.parquet as pq

    return tuple(sorted(row["crop_id"]
                        for row in pq.read_table(path).to_pylist()))


# --- the --skip-scene grouping ----------------------------------------------
@dataclasses.dataclass(frozen=True)
class CoverOnlyScene:
    """NOT a SceneLabel and never persisted as one: no parquet is written for
    a skipped scene stage, so nothing downstream can mistake this for a
    measured label. It exists because split and allocate group crops by scene
    family; with the encoder skipped, the grouping falls back to the FIRST
    cover-admissible family - the measured half of design D5, reused from
    `label_scene.admissible_families`, deterministic, no network and no GPU.
    A crop whose cover admits nothing is disputed, exactly as `eligibility`
    expects to exclude it.
    """
    crop_id: str
    primary_family: str | None
    disputed: bool
    top1_family: str | None
    model_id: str = COVER_ONLY_MODEL_ID


def cover_only_scene(cover: Mapping) -> dict[str, CoverOnlyScene]:
    from data.aerial.corpus.label_scene import (
        admissible_families, load_family_table,
    )

    table = load_family_table()
    out = {}
    for cid, label in cover.items():
        families = admissible_families(label, table)
        first = families[0] if families else None
        out[cid] = CoverOnlyScene(crop_id=cid, primary_family=first,
                                  disputed=first is None, top1_family=first)
    return out


# --- CLI ---------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Checkpointed, network-free continuation: "
                    "qc -> dedup -> label -> split -> allocate -> package "
                    "(V2.3 §4.1)")
    parser.add_argument("--out", required=True,
                        help="corpus root a fetch already populated")
    parser.add_argument("--g1-option", required=True, choices=("a", "b", "c", "d"),
                        help="allocation cap semantics (V2.3 §4.8); "
                             "c (realized, ratified default) or a (nominal)")
    parser.add_argument("--limit", type=int, required=True,
                        help="corpus size ceiling the quota table is built for")
    parser.add_argument("--stop-after", choices=STOP_CHOICES, default=None,
                        help="stop once this stage's checkpoint has landed "
                             "('label' = end of labelling, i.e. scene)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report stage status and the ruling; write nothing")
    parser.add_argument("--skip-scene", action="store_true",
                        help="proceed without RemoteCLIP: split/allocate group "
                             "by the first cover-admissible family, no scene "
                             "table is written, packaging refuses")
    parser.add_argument("--seed", type=int, default=None,
                        help="pipeline seed (default: smoke_build's)")
    parser.add_argument("--device", default=None,
                        help="scene-labelling device (default: auto)")
    parser.add_argument("--workers", type=int, default=None,
                        help="QC worker processes (default: parallel policy)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.g1_option in G1_REFUSED:
        raise SystemExit(G1_REFUSED[args.g1_option])
    # Before ANYTHING can import huggingface_hub: its offline switch is read
    # at import time, and this entrypoint never assumes egress.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

    out_root = Path(args.out)
    if not out_root.exists():
        raise SystemExit(f"--out {out_root} does not exist; this entrypoint "
                         f"continues a corpus a fetch already populated")
    lock_fd = hold_fetch_lock(out_root)
    try:
        return _run(args, out_root)
    finally:
        os.close(lock_fd)


def _run(args, out_root: Path) -> int:
    from data.aerial.corpus.candidate import read_parquet, write_parquet

    cont = out_root / CONTINUATION_DIRNAME
    state_path = cont / STATE_FILENAME
    stop = "scene" if args.stop_after == "label" else args.stop_after
    cap_mode = G1_CAP_MODES[args.g1_option]

    snapshot = corpus_snapshot_sha256(out_root)
    state = read_state(state_path)
    if state is None:
        state = {"snapshot_sha256": snapshot,
                 "g1_option": args.g1_option, "limit": args.limit,
                 "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
                 "stages": {}}
    else:
        if state["snapshot_sha256"] != snapshot:
            raise SystemExit(
                f"corpus snapshot changed under {cont}: state.json records "
                f"{state['snapshot_sha256'][:16]}..., the disk now hashes to "
                f"{snapshot[:16]}... - crops were added or retired since the "
                f"continuation began. Re-run the A1 audit over the new "
                f"snapshot and delete {cont} to restart against it.")
        done_alloc = state["stages"].get("allocate")
        if done_alloc and (done_alloc.get("g1_option") != args.g1_option
                           or done_alloc.get("limit") != args.limit):
            raise SystemExit(
                f"allocation is already checkpointed under the ruling "
                f"g1-option {done_alloc.get('g1_option')!r} limit "
                f"{done_alloc.get('limit')}; re-running with "
                f"{args.g1_option!r}/{args.limit} would mix two rulings in "
                f"one continuation. Delete {cont / STAGE_TABLES['allocate']} "
                f"(and everything downstream) to re-rule.")
        state["g1_option"], state["limit"] = args.g1_option, args.limit

    def complete(stage: str) -> bool:
        """§4.1 stage-skip semantics: parquet on disk AND row in state."""
        if stage not in state["stages"]:
            return False
        table = STAGE_TABLES.get(stage)
        return table is None or (cont / table).exists()

    if args.dry_run:
        print(f"snapshot {snapshot}")
        print(f"ruling: g1-option {args.g1_option} (cap_mode {cap_mode}), "
              f"limit {args.limit}")
        for stage in STAGES:
            status = ("complete" if complete(stage)
                      else "skipped (--skip-scene)"
                      if stage == "scene" and args.skip_scene
                      else "refused (--skip-scene)"
                      if stage == "package" and args.skip_scene
                      else "pending")
            print(f"  {stage}: {status}")
        return 0

    cont.mkdir(parents=True, exist_ok=True)
    write_state(state, state_path)

    def finish(stage: str, *, with_table: bool = True, **row) -> None:
        """Record a stage row - only ever called AFTER its table landed
        (`with_table=False` marks a decision, like a skipped scene, that
        deliberately has no table and therefore never reads as complete)."""
        state["stages"][stage] = {
            "completed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            **({"table": STAGE_TABLES[stage]}
               if with_table and stage in STAGE_TABLES else {}),
            **row}
        write_state(state, state_path)

    # Lazily-loaded stage products: a resumed run must not pay for tables the
    # stages it skips would have held in memory.
    memo: dict = {}

    def survivors():
        if "survivors" not in memo:
            memo["survivors"] = read_parquet(cont / STAGE_TABLES["dedup"])
        return memo["survivors"]

    def shipped_pool():
        return [c for c in survivors()
                if c.qc_status == "pass" and c.dedup_survivor]

    def cover():
        if "cover" not in memo:
            memo["cover"] = read_cover_labels(cont / STAGE_TABLES["cover"])
        return memo["cover"]

    def scene():
        if "scene" not in memo:
            if args.skip_scene:
                memo["scene"] = cover_only_scene(cover())
            else:
                memo["scene"] = read_scene_labels(cont / STAGE_TABLES["scene"])
        return memo["scene"]

    def labelled():
        return [c for c in shipped_pool() if c.crop_id in scene()]

    def seasons():
        # Not checkpointed: pure arithmetic over the candidates' own
        # acquisition fields (§4.1 lists six tables and season is not one).
        from data.aerial.corpus.season import season_table

        if "seasons" not in memo:
            memo["seasons"] = season_table(labelled())
        return memo["seasons"]

    # --- qc ---
    if complete("qc"):
        print("stage: qc - complete, skipping", flush=True)
    else:
        print("stage: qc (rebuilding records from sidecars; the full parse "
              "is >13 min on cephfs at 48k)", flush=True)
        from data.aerial.corpus.fetch import load_records
        from data.aerial.corpus.ingest import qc_candidates

        t0 = time.monotonic()
        records = load_records(out_root)
        if not records:
            raise SystemExit(f"no ingested crops under {out_root / 'crops'}; "
                             f"nothing to continue")
        candidates = qc_candidates(records, out_root=out_root,
                                   workers=args.workers)
        write_parquet(candidates, cont / STAGE_TABLES["qc"])
        finish("qc", rows=len(candidates),
               qc_pass=sum(1 for c in candidates if c.qc_status == "pass"),
               seconds=round(time.monotonic() - t0, 1))
        memo["qc"] = candidates
    if stop == "qc":
        return 0

    # --- dedup ---
    if complete("dedup"):
        print("stage: dedup - complete, skipping", flush=True)
    else:
        print("stage: dedup", flush=True)
        from data.aerial.corpus.dedup import (
            dedup_with_report, png_loader, ratings_from_registry,
        )
        from data.aerial.sources.loader import load_registry
        from scripts.smoke_build import REGISTRY_PATH

        t0 = time.monotonic()
        candidates = memo.get("qc")
        if candidates is None:
            candidates = read_parquet(cont / STAGE_TABLES["qc"])
        out, report = dedup_with_report(
            candidates, ratings=ratings_from_registry(load_registry(REGISTRY_PATH)),
            image_loader=png_loader(out_root), out_root=out_root)
        write_parquet(out, cont / STAGE_TABLES["dedup"])
        finish("dedup", rows=len(out), dedup=report.as_dict(),
               seconds=round(time.monotonic() - t0, 1))
        memo["survivors"] = out
    if stop == "dedup":
        return 0

    # --- label: cover ---
    if complete("cover"):
        print("stage: cover - complete, skipping", flush=True)
    else:
        print("stage: cover (WorldCover windows off the local mirror)",
              flush=True)
        from scripts.smoke_build import cover_labels

        report: dict = {}
        labels = cover_labels(shipped_pool(), report)
        write_cover_labels(labels, cont / STAGE_TABLES["cover"])
        finish("cover", rows=len(labels), report=report["cover"])
        memo["cover"] = labels
    if stop == "cover":
        return 0

    # --- label: scene ---
    if args.skip_scene:
        print("stage: scene - skipped (--skip-scene); split/allocate will "
              "group by the first cover-admissible family", flush=True)
        if state["stages"].get("scene", {}).get("skipped") is not True:
            finish("scene", with_table=False, skipped=True)
    elif complete("scene"):
        print("stage: scene - complete, skipping", flush=True)
    else:
        print("stage: scene (RemoteCLIP from the pre-warmed HF cache)",
              flush=True)
        from scripts.smoke_build import scene_labels

        report = {}
        try:
            labels, _table = scene_labels(shipped_pool(), cover(), out_root,
                                          report, device=args.device)
        except Exception as exc:                          # noqa: BLE001
            raise SystemExit(
                f"scene labelling failed: {type(exc).__name__}: {exc}\n"
                f"This entrypoint runs with HF_HUB_OFFLINE=1 - egress is "
                f"never assumed - so RemoteCLIP must already sit in the HF "
                f"cache. Pre-warm it on a machine with egress "
                f"(huggingface_hub.hf_hub_download of the RemoteCLIP "
                f"checkpoint), point HF_HOME here, and re-run; every "
                f"checkpoint before scene is kept. Or pass --skip-scene to "
                f"proceed without scene labels.") from exc
        write_scene_labels(labels, cont / STAGE_TABLES["scene"])
        finish("scene", rows=len(labels), scene=report["scene"])
        memo["scene"] = labels
    if stop == "scene":
        return 0

    # --- split (V2.3 §4.1 orders split before allocate) ---
    if complete("split"):
        print("stage: split - complete, skipping", flush=True)
    else:
        print("stage: split", flush=True)
        result = _make_splits(labelled(), scene(), seasons(), args)
        write_splits(result.assignment, cont / STAGE_TABLES["split"])
        finish("split", rows=len(result.assignment),
               counts=dict(result.counts), discarded=len(result.discarded),
               scene_skipped=args.skip_scene)
    if stop == "split":
        return 0

    # --- allocate ---
    if complete("allocate"):
        if (not args.skip_scene
                and state["stages"]["allocate"].get("scene_skipped")):
            raise SystemExit(
                f"allocate (and possibly split) were checkpointed under "
                f"--skip-scene, grouped by cover-admissible family; now that "
                f"scene labels exist those groupings are stale. Delete "
                f"{cont / STAGE_TABLES['split']} and "
                f"{cont / STAGE_TABLES['allocate']} to redo them.")
        print("stage: allocate - complete, skipping", flush=True)
    else:
        print(f"stage: allocate (g1-option {args.g1_option}, "
              f"cap_mode {cap_mode}, limit {args.limit})", flush=True)
        alloc = _allocate(labelled(), cover(), scene(), args, cap_mode)
        write_allocation(alloc, cont / STAGE_TABLES["allocate"])
        finish("allocate", rows=len(alloc.selected),
               g1_option=args.g1_option, cap_mode=cap_mode, limit=args.limit,
               scene_skipped=args.skip_scene,
               transition_fraction=round(alloc.transition_fraction, 4),
               projected_total=(alloc.realized.projected_total
                                if alloc.realized else None),
               blocks=[{"block": b.block, "target": b.target,
                        "filled": b.filled, "deficit": b.deficit}
                       for b in alloc.blocks])
        memo["alloc"] = alloc
    if stop == "allocate":
        return 0

    # --- package ---
    if args.skip_scene:
        raise SystemExit(
            "packaging needs real scene labels (ccr_v1 and the shipped table "
            "carry scene_family; a cover-only stand-in must never ship). "
            "Re-run without --skip-scene once the HF cache is warm; every "
            "checkpoint through allocate is kept.")
    if state["stages"].get("package"):
        print("stage: package - complete, skipping", flush=True)
        return 0
    print("stage: package", flush=True)
    _package(out_root, cont, memo, labelled(), cover(), scene(), seasons(),
             args, cap_mode, finish)
    return 0


def _make_splits(labelled, scene_map, seasons, args):
    from data.aerial.corpus.splits import make_splits
    from scripts.smoke_build import DEFAULT_SEED

    families = {c.crop_id: (scene_map[c.crop_id].primary_family
                            or scene_map[c.crop_id].top1_family
                            or "family_disputed") for c in labelled}
    seed = DEFAULT_SEED if args.seed is None else args.seed
    return make_splits(labelled, families=families, seasons=seasons,
                       cap=max(1, args.limit // 20), seed=str(seed))


def _allocate(labelled, cover_map, scene_map, args, cap_mode: str):
    from data.aerial.corpus.allocate import allocate, quota_table
    from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES
    from scripts.smoke_build import DEFAULT_SEED

    seed = DEFAULT_SEED if args.seed is None else args.seed
    quotas = quota_table(args.limit, QUOTA_FAMILY_SHARES)
    return allocate(labelled, cover=cover_map, scene=scene_map, quotas=quotas,
                    family_shares=QUOTA_FAMILY_SHARES, seed=str(seed),
                    cap_mode=cap_mode)


def _package(out_root, cont, memo, labelled, cover_map, scene_map, seasons,
             args, cap_mode, finish) -> None:
    """The packaging stage. `make_splits` and `allocate` are seeded and
    deterministic, so a resumed run that skipped them re-derives their result
    objects and CHECKS them against the checkpointed tables - a mismatch
    means the inputs drifted, and refusing is the only honest move."""
    from data.aerial.corpus.ccr import build_ccr
    from data.aerial.corpus.package import package
    from data.aerial.corpus.season import season_shortfalls
    from data.aerial.probe.runner import ProbeStore
    from data.aerial.sources.loader import load_registry
    from data.aerial.sources.stores import LicenceStore
    from scripts.smoke_build import LICENCES_PATH, PROBES_PATH, REGISTRY_PATH

    split_result = _make_splits(labelled, scene_map, seasons, args)
    if split_result.assignment != read_splits(cont / STAGE_TABLES["split"]):
        raise SystemExit("re-derived splits disagree with splits.parquet; "
                         "the continuation inputs drifted - re-audit")
    alloc = memo.get("alloc") or _allocate(labelled, cover_map, scene_map,
                                           args, cap_mode)
    if tuple(sorted(alloc.selected)) != read_allocation(
            cont / STAGE_TABLES["allocate"]):
        raise SystemExit("re-derived allocation disagrees with "
                         "allocation.parquet; the continuation inputs "
                         "drifted - re-audit")

    selected = [c for c in labelled if c.crop_id in set(alloc.selected)]
    shipped = [c for c in selected if c.crop_id in split_result.assignment]
    if not shipped:
        raise SystemExit("nothing to package: allocation and splits share "
                         "no crop")
    ccr = {c.crop_id: build_ccr(c, cover_map[c.crop_id],
                                scene_map[c.crop_id], seasons[c.crop_id])
           for c in shipped}
    registry = load_registry(REGISTRY_PATH)
    pkg = package(shipped, cover=cover_map, scene=scene_map, seasons=seasons,
                  splits=split_result.assignment, ccr=ccr, alloc=alloc,
                  split_result=split_result,
                  season_shortfalls=season_shortfalls(labelled, seasons),
                  registry=registry, probe_store=ProbeStore(PROBES_PATH),
                  licence_store=LicenceStore(LICENCES_PATH),
                  out_dir=out_root / "release", crops_root=out_root,
                  scene_model_id=scene_map[shipped[0].crop_id].model_id)
    finish("package", rows=pkg.rows, shards=len(pkg.shards),
           files=list(pkg.files))


if __name__ == "__main__":
    raise SystemExit(main())
