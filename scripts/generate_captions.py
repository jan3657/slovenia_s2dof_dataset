"""The production caption stage (D-016): ccr_v2 + both caption tiers, at scale.

Run from the repository root:

    python scripts/generate_captions.py --corpus /path/to/pilot50k \\
        --sample 1000 --seed 1 --workers 32 --out reports/captions_run_1k

Promotes `scripts/captions_v2_demo.py`'s fresh-build path to a standalone,
resumable, parallel stage that emits a caption parquet dataset keyed by
`crop_id` + `caption_policy_version`, to be JOINED at packaging rather than
computed inside it. Orchestration only: every measurement and rendering rule
lives in the modules it reuses (`label_cover`, `season`, `texture_stats`,
`ccr_v2`, `captions_v2`).

The corpus is STRICTLY READ-ONLY and a fetch may be appending to it while
this runs. Safety against that is the PIN: crop selection is resolved once,
written to `<out>/pinned_crop_ids.txt` BEFORE any crop is processed, and
every run against that output dir - first or resumed - processes exactly the
pinned list. A crop that appears after the pin does not exist for this run.

Output dataset in --out:

    pinned_crop_ids.txt        the pin, one crop_id per line, sorted
    captions-{i:05d}.parquet   shards over the pinned list in sorted crop_id
                               order (deterministic crops->shard assignment,
                               so a resume is stable); rows sorted within a
                               shard, so shard bytes do not depend on worker
                               count or completion order
    manifest.json              run args, code versions, per-shard row counts,
                               sha256s and failure ledgers; rewritten
                               atomically after EACH shard - a shard is
                               complete iff its file exists, its manifest row
                               is present and the sha256 matches
    failures.parquet           (crop_id, stage, error) - a per-crop failure
                               NEVER aborts the run
    caption_run_report.{json,md}  throughput + 1M extrapolation, surface AND
                               canonical entropy per tier per block, the
                               zero-contradiction sweep, a fresh-subprocess
                               determinism check, the failure summary
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pandas as pd                                    # noqa: E402
from PIL import Image                                  # noqa: E402

from data.aerial.corpus.captions_v2 import (           # noqa: E402
    CAPTION_POLICY_VERSION, canonical_atoms, caption_contradictions,
    render_caption,
)
from data.aerial.corpus.ccr_v2 import (                # noqa: E402
    CCR_V2_SCHEMA, LABEL_CODE_VERSION, build_ccr_v2, ccr_v2_to_json,
)
from data.aerial.corpus.label_cover import (           # noqa: E402
    LocalFirstTileOpener, absent_tiles_from_lock, cover_label,
    read_cover_window,
)
from data.aerial.corpus.parallel import default_workers  # noqa: E402
from data.aerial.corpus.season import season_for_candidate  # noqa: E402
from data.aerial.corpus.texture_stats import (         # noqa: E402
    HR_TEXTURE_PROVENANCE, texture_stats,
)

# The worktree checkout holds only the mirror's lockfile; the ~11 GB of tiles
# live in the main checkout (gitignored build artifact, read-only here) -
# the same default `scripts/captions_v2_demo.py` used.
DEFAULT_MIRROR = Path("/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset"
                      "/data/aerial/corpus/worldcover")

PINNED_FILENAME = "pinned_crop_ids.txt"
MANIFEST_FILENAME = "manifest.json"
FAILURES_FILENAME = "failures.parquet"
REPORT_STEM = "caption_run_report"

SHARD_COLUMNS = ("crop_id", "block", "caption_policy_version", "ccr_v2",
                 "caption_tier0", "caption_tier1", "canonical_tuple",
                 "semantic_hash")
STAGES = ("io", "cover", "texture", "render")
RECHECK_CROPS = 50
EXTRAPOLATION_WORKERS = 62      # single node: 64 cores minus the usual two
EXTRAPOLATION_CROPS = 1_000_000
MAX_ERROR_CHARS = 500


def shard_name(index: int) -> str:
    return f"captions-{index:05d}.parquet"


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_to_parquet(frame: pd.DataFrame, path: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    try:
        frame.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ── corpus scan and the pin ──────────────────────────────────────────────────
def scan_corpus(corpus: Path) -> dict[str, tuple[str, str]]:
    """crop_id -> (block, sidecar path) for every matched PNG+JSON pair.

    Sorted traversal, so the scan itself is deterministic; but note the pin,
    not this scan, is what a resumed run trusts - the corpus may have grown.
    """
    crops_root = corpus / "crops"
    index: dict[str, tuple[str, str]] = {}
    for block_dir in sorted(p for p in crops_root.iterdir() if p.is_dir()):
        for sidecar in sorted(block_dir.glob("*/*.json")):
            if sidecar.name.endswith(".reject.json"):
                continue
            if sidecar.with_suffix(".png").exists():
                index[sidecar.stem] = (block_dir.name, str(sidecar))
    return index


def stratified_quotas(n: int, pools: dict[str, int]) -> dict[str, int]:
    """Equal shares per block, capped at supply, shortfall redistributed to
    the blocks that still have crops - deterministic, no randomness."""
    quotas = {b: 0 for b in sorted(pools)}
    remaining = n
    active = [b for b in sorted(pools) if pools[b] > 0]
    while remaining > 0 and active:
        share = max(1, remaining // len(active))
        progressed = False
        for block in list(active):
            take = min(share, pools[block] - quotas[block], remaining)
            if take > 0:
                quotas[block] += take
                remaining -= take
                progressed = True
            if quotas[block] >= pools[block]:
                active.remove(block)
            if remaining == 0:
                break
        if not progressed:
            break
    return quotas


def select_crop_ids(args, index: dict[str, tuple[str, str]]) -> list[str]:
    if args.all:
        return sorted(index)
    if args.crop_ids is not None:
        lines = Path(args.crop_ids).read_text(encoding="utf-8").split()
        return sorted(set(lines))
    by_block: dict[str, list[str]] = {}
    for crop_id, (block, _) in index.items():
        by_block.setdefault(block, []).append(crop_id)
    quotas = stratified_quotas(args.sample,
                               {b: len(v) for b, v in by_block.items()})
    rng = random.Random(args.seed)
    chosen: list[str] = []
    for block in sorted(by_block):
        chosen.extend(rng.sample(sorted(by_block[block]), quotas[block]))
    return sorted(chosen)


def selection_signature(args) -> dict:
    if args.all:
        return {"mode": "all"}
    if args.crop_ids is not None:
        payload = Path(args.crop_ids).read_bytes()
        return {"mode": "crop_ids",
                "sha256": hashlib.sha256(payload).hexdigest()}
    return {"mode": "sample", "n": args.sample, "seed": args.seed}


# ── the per-crop worker ──────────────────────────────────────────────────────
_OPENER: LocalFirstTileOpener | None = None


def _process_init(mirror: str) -> None:
    """Per-process: one opener, reused for every crop the worker labels."""
    global _OPENER
    root = Path(mirror)
    _OPENER = LocalFirstTileOpener(root=root,
                                   absent=absent_tiles_from_lock(root))


def _parse_date(value):
    return date.fromisoformat(value[:10]) if value else None


def semantic_hash(record: dict, meta: dict) -> str:
    """V2.3 §4.7: sha256 over (canonical ccr_v2 JSON, cover vector, crop
    geometry, acquisition interval, worldcover_version)."""
    slots = record.get("slots") or {}
    payload = {
        "ccr_v2": ccr_v2_to_json(record),
        "cover_proportions": (slots.get("cover_proportions") or {}).get("value"),
        "geometry": {"bbox": list(meta["bbox"]), "crs": meta["crs"],
                     "centroid_lonlat": list(meta["centroid_lonlat"])},
        "acquisition": {"start": meta.get("acquired_start"),
                        "end": meta.get("acquired_end"),
                        "precision": meta.get("acquired_precision")},
        "worldcover_version": record.get("worldcover_version"),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def process_crop(item: tuple[str, str]) -> dict:
    """One pinned crop, end to end. Returns either a shard row or a ledger
    failure - never raises, because one bad crop may not cost the run."""
    crop_id, sidecar = item
    timings: dict[str, float] = {}
    stage = "io"
    try:
        t0 = time.perf_counter()
        meta = json.loads(Path(sidecar).read_text(encoding="utf-8"))
        with Image.open(Path(sidecar).with_suffix(".png")) as png:
            rgb = png.convert("RGB")
            rgb.load()
        timings["io"] = time.perf_counter() - t0

        stage = "cover"
        t0 = time.perf_counter()
        bbox = tuple(meta["bbox"])
        codes, transform, keys = read_cover_window(
            bbox, meta["crs"], open_dataset=_OPENER)
        cover = cover_label(meta["crop_id"], codes, transform,
                            crop_crs=meta["crs"], crop_bbox=bbox, keys=keys)
        timings["cover"] = time.perf_counter() - t0

        stage = "texture"
        t0 = time.perf_counter()
        stats = texture_stats(rgb, cover.as_dict())
        timings["texture"] = time.perf_counter() - t0

        stage = "render"
        t0 = time.perf_counter()
        shim = SimpleNamespace(
            crop_id=meta["crop_id"],
            centroid_lonlat=tuple(meta["centroid_lonlat"]),
            acquired_start=_parse_date(meta.get("acquired_start")),
            acquired_end=_parse_date(meta.get("acquired_end")),
            acquired_precision=meta.get("acquired_precision") or "year")
        season = season_for_candidate(shim)
        record = build_ccr_v2(meta, cover,
                              {"season": season,
                               "precision": shim.acquired_precision},
                              scene=None, hr_texture=stats)
        row = {
            "crop_id": meta["crop_id"],
            "block": meta["block"],
            "caption_policy_version": CAPTION_POLICY_VERSION,
            "ccr_v2": ccr_v2_to_json(record),
            "caption_tier0": render_caption(record, tier=0),
            "caption_tier1": render_caption(record, tier=1),
            "canonical_tuple": json.dumps(
                {"tier0": [list(a) for a in canonical_atoms(record, 0)],
                 "tier1": [list(a) for a in canonical_atoms(record, 1)]}),
            "semantic_hash": semantic_hash(record, meta),
        }
        timings["render"] = time.perf_counter() - t0
        return {"crop_id": crop_id, "row": row, "failure": None,
                "timings": timings}
    except Exception as exc:                               # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
        return {"crop_id": crop_id, "row": None,
                "failure": {"stage": stage, "error": error},
                "timings": timings}


# ── shard processing ─────────────────────────────────────────────────────────
def process_shard(shard_ids: list[str], index: dict[str, tuple[str, str]],
                  mirror: Path, workers: int) -> tuple[list[dict],
                                                       list[dict], dict]:
    """Rows, failures, and stage-time sums for one shard. Row and failure
    order is canonical (sorted crop_id), so neither worker count nor
    completion order can reach the bytes on disk."""
    items, failures = [], []
    for crop_id in shard_ids:
        entry = index.get(crop_id)
        if entry is None:
            failures.append({"crop_id": crop_id, "stage": "resolve",
                             "error": "pinned crop_id has no matched "
                                      "PNG+JSON pair in the corpus"})
        else:
            items.append((crop_id, entry[1]))

    if workers <= 1:
        _process_init(str(mirror))
        results = [process_crop(item) for item in items]
    else:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=workers,
                                 initializer=_process_init,
                                 initargs=(str(mirror),)) as pool:
            results = list(pool.map(process_crop, items, chunksize=4))

    rows = []
    stage_seconds = {s: 0.0 for s in STAGES}
    for result in results:
        for stage, seconds in result["timings"].items():
            stage_seconds[stage] += seconds
        if result["row"] is not None:
            rows.append(result["row"])
        else:
            failures.append({"crop_id": result["crop_id"],
                             **result["failure"]})
    rows.sort(key=lambda r: r["crop_id"])
    failures.sort(key=lambda f: f["crop_id"])
    return rows, failures, stage_seconds


def write_shard(rows: list[dict], path: Path) -> tuple[int, str]:
    frame = pd.DataFrame(rows, columns=list(SHARD_COLUMNS)).astype(str) \
        if rows else pd.DataFrame({c: pd.Series(dtype=str)
                                   for c in SHARD_COLUMNS})
    _atomic_to_parquet(frame, path)
    return len(frame), _sha256_file(path)


def write_failures(manifest: dict, out: Path) -> None:
    failures = [f for entry in manifest["shards"].values()
                for f in entry["failures"]]
    failures.sort(key=lambda f: f["crop_id"])
    frame = (pd.DataFrame(failures, columns=["crop_id", "stage", "error"])
             .astype(str) if failures else
             pd.DataFrame({c: pd.Series(dtype=str)
                           for c in ("crop_id", "stage", "error")}))
    _atomic_to_parquet(frame, out / FAILURES_FILENAME)


def shard_is_complete(manifest: dict, out: Path, name: str) -> bool:
    entry = manifest["shards"].get(name)
    if entry is None:
        return False
    path = out / name
    return path.exists() and _sha256_file(path) == entry["sha256"]


# ── entropy statistics (lifted from scripts/captions_v2_demo.py) ─────────────
def caption_entropy_bits(values) -> float:
    counts = Counter(values)
    total = sum(counts.values())
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def chao1(values) -> float:
    counts = Counter(values)
    observed = len(counts)
    f1 = sum(1 for c in counts.values() if c == 1)
    f2 = sum(1 for c in counts.values() if c == 2)
    if f2 > 0:
        return observed + f1 * f1 / (2.0 * f2)
    return observed + f1 * (f1 - 1) / 2.0


def surface_stats(captions, words) -> dict:
    return {"n": len(captions), "distinct": len(set(captions)),
            "entropy_bits": round(caption_entropy_bits(captions), 4),
            "chao1": round(chao1(captions), 1),
            "mean_words": round(statistics.mean(words), 2),
            "median_words": statistics.median(words)}


def canonical_stats(tuples) -> dict:
    return {"n": len(tuples), "distinct": len(set(tuples)),
            "entropy_bits": round(caption_entropy_bits(tuples), 4),
            "chao1": round(chao1(tuples), 1)}


def entropy_tables(frame: pd.DataFrame) -> dict:
    canon = {0: [], 1: []}
    for value in frame["canonical_tuple"]:
        parsed = json.loads(value)
        for tier in (0, 1):
            canon[tier].append("|".join(
                f"{s}={c}" for s, c in parsed[f"tier{tier}"]))
    frame = frame.assign(_canon0=canon[0], _canon1=canon[1])
    out: dict = {}
    blocks = sorted(frame["block"].unique())
    for scope, members in [("all", frame)] + [
            (b, frame[frame["block"] == b]) for b in blocks]:
        per_tier = {}
        for tier in (0, 1):
            captions = members[f"caption_tier{tier}"].tolist()
            per_tier[str(tier)] = {
                "surface": surface_stats(
                    captions, [len(c.split()) for c in captions]),
                "canonical": canonical_stats(
                    members[f"_canon{tier}"].tolist()),
            }
        out[scope] = per_tier
    return out


# ── the mechanical gates ─────────────────────────────────────────────────────
def contradiction_sweep(frame: pd.DataFrame) -> dict:
    """Zero-contradiction over EVERY generated caption, both tiers, with the
    same checker the test suite runs (`captions_v2.caption_contradictions`)."""
    total = 0
    examples: list[dict] = []
    for _, row in frame.iterrows():
        record = json.loads(row["ccr_v2"])
        for tier in (0, 1):
            found = caption_contradictions(row[f"caption_tier{tier}"], record)
            if found:
                total += len(found)
                if len(examples) < 5:
                    examples.append({"crop_id": row["crop_id"], "tier": tier,
                                     "contradictions": list(found)})
    return {"captions_checked": 2 * len(frame), "total": total,
            "examples": examples}


def determinism_check(frame: pd.DataFrame, index: dict, mirror: Path,
                      out: Path, seed: int) -> dict:
    """Re-render up to RECHECK_CROPS random pinned crops in a FRESH
    subprocess and demand byte-identity on every emitted column."""
    rng = random.Random(f"recheck:{seed}")
    available = [c for c in frame["crop_id"] if c in index]
    sample = sorted(rng.sample(available, min(RECHECK_CROPS, len(available))))
    request = {"mirror": str(mirror),
               "items": [{"crop_id": c, "sidecar": index[c][1]}
                         for c in sample]}
    request_path = out / ".recheck_request.json"
    _atomic_write_text(request_path, json.dumps(request))
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()),
         "--recheck", str(request_path)],
        capture_output=True, text=True, check=True, cwd=str(REPO_ROOT))
    elapsed = time.perf_counter() - started
    request_path.unlink(missing_ok=True)
    fresh = json.loads(proc.stdout)

    compared = ("ccr_v2", "caption_tier0", "caption_tier1",
                "canonical_tuple", "semantic_hash")
    mismatches = []
    by_id = frame.set_index("crop_id")
    for crop_id in sample:
        row = by_id.loc[crop_id]
        rerun = fresh.get(crop_id)
        if rerun is None:
            mismatches.append({"crop_id": crop_id, "column": "(missing)"})
            continue
        for column in compared:
            if str(row[column]) != rerun.get(column):
                mismatches.append({"crop_id": crop_id, "column": column})
    return {"crops_rechecked": len(sample), "columns": list(compared),
            "mismatches": len(mismatches), "identical": not mismatches,
            "detail": mismatches[:10], "subprocess_seconds": round(elapsed, 2)}


def run_recheck(request_path: Path) -> int:
    """The subprocess side of the determinism check: same worker code, fresh
    interpreter, rows to stdout."""
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    _process_init(request["mirror"])
    out = {}
    for item in request["items"]:
        result = process_crop((item["crop_id"], item["sidecar"]))
        if result["row"] is not None:
            out[item["crop_id"]] = {
                k: result["row"][k]
                for k in ("ccr_v2", "caption_tier0", "caption_tier1",
                          "canonical_tuple", "semantic_hash")}
    json.dump(out, sys.stdout)
    return 0


def multi_tile_summary(frame: pd.DataFrame, failures: pd.DataFrame) -> dict:
    """Crops whose WorldCover window spans several tiles used to be refused
    outright; the mosaic path (V2.3 §4.4) reads them piecewise. Count the
    rescues so the fix's yield is a reported number, not an anecdote."""
    rescued = 0
    for value in frame["ccr_v2"]:
        keys = (json.loads(value)["slots"].get("worldcover_keys")
                or {}).get("value") or []
        if len(keys) > 1:
            rescued += 1
    cover_failures = int((failures["stage"] == "cover").sum()) \
        if len(failures) else 0
    return {"multi_tile_crops_succeeded": rescued,
            "cover_stage_failures": cover_failures}


# ── the report ───────────────────────────────────────────────────────────────
def throughput_report(stage_seconds: dict, processed: int, wall_s: float,
                      workers: int) -> dict:
    if processed == 0:
        return {"crops_processed_this_run": 0}
    per_crop_worker_s = sum(stage_seconds.values()) / processed
    per_stage = {s: round(stage_seconds[s] / processed, 4) for s in STAGES}
    projected_s = (EXTRAPOLATION_CROPS * per_crop_worker_s
                   / EXTRAPOLATION_WORKERS)
    return {
        "crops_processed_this_run": processed,
        "workers": workers,
        "wall_seconds": round(wall_s, 2),
        "wall_s_per_crop": round(wall_s / processed, 4),
        "crops_per_second": round(processed / wall_s, 2),
        "worker_s_per_crop": round(per_crop_worker_s, 4),
        "worker_s_per_crop_by_stage": per_stage,
        "parallel_efficiency": round(
            sum(stage_seconds.values()) / (wall_s * workers), 3),
        "extrapolation_1m": {
            "crops": EXTRAPOLATION_CROPS,
            "workers": EXTRAPOLATION_WORKERS,
            "projected_seconds": round(projected_s),
            "projected_hours": round(projected_s / 3600.0, 2),
            "basis": "measured worker-seconds per crop, ideal scaling to "
                     f"{EXTRAPOLATION_WORKERS} workers on one node",
        },
    }


def failure_summary(failures: pd.DataFrame, pinned: int) -> dict:
    by_stage = (failures.groupby("stage")["crop_id"].count().to_dict()
                if len(failures) else {})
    return {"total": int(len(failures)), "pinned": pinned,
            "rate": round(len(failures) / pinned, 4) if pinned else 0.0,
            "by_stage": {k: int(v) for k, v in sorted(by_stage.items())},
            "first_error_per_stage": {
                stage: failures[failures["stage"] == stage]["error"].iloc[0]
                for stage in sorted(by_stage)} if len(failures) else {}}


def _entropy_markdown(tables: dict) -> list[str]:
    lines = ["| scope | tier | n | surface distinct | surface entropy "
             "(bits) | surface Chao1 | canonical distinct | canonical "
             "entropy (bits) | canonical Chao1 | mean words |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for scope, per_tier in tables.items():
        for tier in ("0", "1"):
            s = per_tier[tier]["surface"]
            c = per_tier[tier]["canonical"]
            lines.append(
                f"| {scope} | {tier} | {s['n']} | {s['distinct']} | "
                f"{s['entropy_bits']:.2f} | {s['chao1']:.0f} | "
                f"{c['distinct']} | {c['entropy_bits']:.2f} | "
                f"{c['chao1']:.0f} | {s['mean_words']:.1f} |")
    return lines


def write_report(out: Path, report: dict) -> None:
    _atomic_write_text(out / f"{REPORT_STEM}.json",
                       json.dumps(report, indent=2, sort_keys=True) + "\n")
    t = report["throughput"]
    d = report["determinism"]
    c = report["contradictions"]
    f = report["failures"]
    m = report["multi_tile"]
    lines = [
        "# caption run report",
        "",
        f"Generated {report['generated']} by `scripts/generate_captions.py` "
        f"(caption policy `{report['code_versions']['caption_policy_version']}`, "
        f"label code `{report['code_versions']['label_code_version']}`).",
        "",
        f"Pinned {report['pinned']} crops; {report['rows']} caption rows in "
        f"{report['shard_count']} shard(s); {f['total']} failures "
        f"({f['rate']:.2%}).",
        "",
        "## Throughput",
        "",
    ]
    if t.get("crops_processed_this_run"):
        stage = t["worker_s_per_crop_by_stage"]
        e = t["extrapolation_1m"]
        lines += [
            f"- {t['crops_processed_this_run']} crops in "
            f"{t['wall_seconds']} s wall on {t['workers']} workers = "
            f"{t['wall_s_per_crop']} s/crop wall "
            f"({t['crops_per_second']} crops/s).",
            f"- Worker time {t['worker_s_per_crop']} s/crop: io "
            f"{stage['io']}, cover {stage['cover']}, texture "
            f"{stage['texture']}, render {stage['render']}. Parallel "
            f"efficiency {t['parallel_efficiency']:.0%}.",
            f"- **1M extrapolation** at {e['workers']} workers, one node: "
            f"{e['projected_hours']} h ({e['basis']}).",
        ]
    else:
        lines += ["- Nothing processed this run (all shards were already "
                  "complete)."]
    lines += [
        "",
        "## Caption diversity (surface strings vs canonical semantic "
        "content)",
        "",
        "Canonical = the sorted (slot, category) atom tuple the renderer "
        "commits to before any paraphrase, synonym or ordering draw; "
        "surface entropy above canonical entropy is pure wording.",
        "",
        *_entropy_markdown(report["entropy"]),
        "",
        "## Zero-contradiction sweep",
        "",
        f"- {c['captions_checked']} captions checked (both tiers), "
        f"**{c['total']} contradictions** "
        f"({'PASS' if c['total'] == 0 else 'FAIL'}).",
        "",
        "## Determinism (fresh subprocess)",
        "",
        f"- {d['crops_rechecked']} crops re-rendered in a fresh interpreter "
        f"across columns {', '.join(d['columns'])}: {d['mismatches']} "
        f"mismatches ({'PASS' if d['identical'] else 'FAIL'}).",
        "",
        "## Multi-tile (mosaic) crops",
        "",
        f"- {m['multi_tile_crops_succeeded']} crops whose WorldCover window "
        f"spans several tiles were labelled successfully (previously refused "
        f"outright); {m['cover_stage_failures']} crops still failed at the "
        f"cover stage.",
        "",
        "## Failures",
        "",
        f"- {f['total']} of {f['pinned']} pinned crops failed "
        f"({f['rate']:.2%}); by stage: "
        f"{json.dumps(f['by_stage']) if f['by_stage'] else 'none'}.",
    ]
    for stage, error in f.get("first_error_per_stage", {}).items():
        lines.append(f"  - first `{stage}` error: `{error}`")
    _atomic_write_text(out / f"{REPORT_STEM}.md", "\n".join(lines) + "\n")


# ── orchestration ────────────────────────────────────────────────────────────
def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path,
                        help="corpus root (holds crops/<block>/...)")
    parser.add_argument("--out", type=Path,
                        help="output dataset dir (shards, manifest, report)")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--sample", type=int, default=None,
                           help="stratified per-block sample size, pinned "
                                "before processing")
    selection.add_argument("--crop-ids", type=Path, default=None,
                           help="file of crop_ids, one per line")
    selection.add_argument("--all", action="store_true",
                           help="every matched pair in the corpus")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--workers", type=int, default=None,
                        help=f"default: cpu_count-2 ({default_workers()} "
                             f"here)")
    parser.add_argument("--shard-size", type=int, default=5000)
    parser.add_argument("--mirror", type=Path, default=DEFAULT_MIRROR,
                        help="WorldCover tile mirror (read-only)")
    parser.add_argument("--recheck", type=Path, default=None,
                        help=argparse.SUPPRESS)   # internal: subprocess side
    args = parser.parse_args(argv)
    if args.recheck is None:
        if args.corpus is None or args.out is None:
            parser.error("--corpus and --out are required")
        if not (args.all or args.sample is not None
                or args.crop_ids is not None):
            parser.error("pick a crop selection: --sample N | "
                         "--crop-ids FILE | --all")
        if args.sample is not None and args.sample <= 0:
            parser.error("--sample must be positive")
        if args.shard_size <= 0:
            parser.error("--shard-size must be positive")
    return args


def load_manifest(out: Path) -> dict | None:
    path = out / MANIFEST_FILENAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.recheck is not None:
        return run_recheck(args.recheck)

    workers = args.workers if args.workers is not None else default_workers()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    selection = selection_signature(args)
    manifest = load_manifest(out)
    if manifest is not None:
        previous = manifest["run"]
        if (previous["selection"] != selection
                or previous["shard_size"] != args.shard_size):
            raise SystemExit(
                f"{out / MANIFEST_FILENAME} records selection "
                f"{previous['selection']} with shard_size "
                f"{previous['shard_size']}; this invocation asks for "
                f"{selection} with shard_size {args.shard_size}. A resumed "
                f"run must keep the selection it pinned - use a fresh --out "
                f"for a different one.")

    index = scan_corpus(args.corpus)

    # THE PIN. Written before any crop is processed; a resumed run reuses it
    # verbatim, so files appearing mid-run (a live fetch) cannot move the
    # sample.
    pinned_path = out / PINNED_FILENAME
    if pinned_path.exists():
        pinned = pinned_path.read_text(encoding="utf-8").split()
    else:
        pinned = select_crop_ids(args, index)
        _atomic_write_text(pinned_path, "\n".join(pinned) + "\n")
    print(f"pinned {len(pinned)} crops "
          f"({'reused ' + PINNED_FILENAME if manifest else 'fresh pin'})",
          flush=True)

    if manifest is None:
        manifest = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "code_versions": {
                "caption_policy_version": CAPTION_POLICY_VERSION,
                "label_code_version": LABEL_CODE_VERSION,
                "ccr_schema": CCR_V2_SCHEMA,
                "hr_texture_provenance": HR_TEXTURE_PROVENANCE,
            },
            "run": {"corpus": str(args.corpus), "mirror": str(args.mirror),
                    "selection": selection, "seed": args.seed,
                    "shard_size": args.shard_size},
            "pinned": {"file": PINNED_FILENAME, "count": len(pinned),
                       "sha256": _sha256_file(pinned_path)},
            "shards": {},
        }

    # Deterministic crops->shard assignment: sorted crop_id order, fixed
    # chunking - stable across resumes by construction.
    ordered = sorted(pinned)
    shards = [ordered[i:i + args.shard_size]
              for i in range(0, len(ordered), args.shard_size)]

    processed = 0
    wall_started = time.perf_counter()
    stage_totals = {s: 0.0 for s in STAGES}
    for i, shard_ids in enumerate(shards):
        name = shard_name(i)
        if shard_is_complete(manifest, out, name):
            print(f"{name}: complete ({manifest['shards'][name]['rows']} "
                  f"rows), skipping", flush=True)
            continue
        started = time.perf_counter()
        rows, failures, stage_seconds = process_shard(
            shard_ids, index, args.mirror, workers)
        n_rows, sha = write_shard(rows, out / name)
        manifest["shards"][name] = {
            "index": i, "assigned": len(shard_ids), "rows": n_rows,
            "sha256": sha, "failures": failures,
        }
        _atomic_write_text(out / MANIFEST_FILENAME,
                           json.dumps(manifest, indent=2, sort_keys=True)
                           + "\n")
        write_failures(manifest, out)
        processed += len(shard_ids) - sum(
            1 for f in failures if f["stage"] == "resolve")
        for stage in STAGES:
            stage_totals[stage] += stage_seconds[stage]
        print(f"{name}: {n_rows} rows, {len(failures)} failures, "
              f"{time.perf_counter() - started:.1f}s", flush=True)
    wall_s = time.perf_counter() - wall_started

    if not (out / FAILURES_FILENAME).exists():
        write_failures(manifest, out)

    report_json = out / f"{REPORT_STEM}.json"
    if processed == 0 and report_json.exists():
        print("all shards were already complete; report left as written",
              flush=True)
        return 0

    frame = pd.concat(
        [pd.read_parquet(out / name) for name in
         (shard_name(i) for i in range(len(shards)))],
        ignore_index=True) if shards else pd.DataFrame(
            {c: pd.Series(dtype=str) for c in SHARD_COLUMNS})
    failures_frame = pd.read_parquet(out / FAILURES_FILENAME)

    report = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "code_versions": manifest["code_versions"],
        "run": {**manifest["run"], "workers": workers},
        "pinned": len(pinned),
        "rows": int(len(frame)),
        "shard_count": len(shards),
        "throughput": throughput_report(stage_totals, processed, wall_s,
                                        workers),
        "entropy": entropy_tables(frame) if len(frame) else {},
        "contradictions": contradiction_sweep(frame),
        "determinism": determinism_check(frame, index, args.mirror, out,
                                         args.seed),
        "multi_tile": multi_tile_summary(frame, failures_frame),
        "failures": failure_summary(failures_frame, len(pinned)),
    }
    write_report(out, report)
    print(f"report: {report_json}", flush=True)
    print(f"contradictions: {report['contradictions']['total']}; "
          f"determinism identical: {report['determinism']['identical']}; "
          f"failures: {report['failures']['total']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
