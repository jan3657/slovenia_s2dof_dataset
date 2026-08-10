#!/usr/bin/env python
"""Build the vector and terrain enrichment slots for a crop list.

    python scripts/build_enrichment.py --corpus <pilot50k> \
        --crops <ids.txt|seed_sample.json|gold_labels.jsonl> \
        --out /path/to/enrichment --workers 3

Writes one JSON of ccr_v3 slots per crop and is resumable by re-running.
Overpass is a shared public service, so concurrency defaults to 3 and is
capped: this stage is polite by construction rather than by remembering.

Slots produced: `roads`, `buildings`, `water_vector`,
`orientation_morphology`, `settlement` (OSM) and `terrain` (GLO-30).
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.crop_index import load_index  # noqa: E402
from data.aerial.corpus.dem_terrain import read_terrain  # noqa: E402
from data.aerial.corpus.osm_vectors import osm_slots  # noqa: E402
from data.aerial.corpus.s2in_io import apply_gdal_env  # noqa: E402

MAX_WORKERS = 4
_lock = threading.Lock()


def log(message: str) -> None:
    with _lock:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def load_crop_ids(path: Path) -> list[tuple[str, str | None]]:
    text = path.read_text()
    if path.suffix == ".json":
        payload = json.loads(text)
        crops = payload.get("crops", payload)
        return [(c["crop_id"], c.get("block")) for c in crops]
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            record = json.loads(line)
            out.append((record["crop_id"], record.get("block")))
        else:
            out.append((line, None))
    return out


_INDEX: dict[str, str] = {}


def find_meta(corpus: Path, crop_id: str, block: str | None) -> dict | None:
    path = _INDEX.get(crop_id)
    if path is None:
        return None
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def build_one(crop_id: str, meta_path: str, out: Path,
              sources: tuple[str, ...] = ("osm", "dem")) -> dict:
    """Worker entry point, one crop per process.

    Processes rather than threads for the same reason the S2 fetch needs
    them: GDAL's /vsicurl layer wedges under sustained many-threaded use in
    one interpreter and the run goes quiet with no exception and no CPU -
    observed here at 24 threads after about 2,000 crops. Only the crop's own
    sidecar path crosses the boundary, so the 57k-entry index is not pickled
    once per task.
    """
    apply_gdal_env()
    target = out / f"{crop_id}.json"
    try:
        meta = json.loads(Path(meta_path).read_text())
    except (OSError, ValueError) as error:
        raise FileNotFoundError(f"unreadable sidecar for {crop_id}") from error
    started = time.time()
    slots = osm_slots(meta) if "osm" in sources else {}
    if "dem" in sources:
        slots["terrain"] = read_terrain(meta)
    payload = {"crop_id": crop_id, "block": meta.get("block"),
               "seconds": round(time.time() - started, 2), "slots": slots}
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1, default=str))
    tmp.replace(target)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--crops", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--sources", default="osm,dem",
                        help="comma-separated subset of {osm,dem}; the OSM "
                             "half needs Overpass or a local store and is the "
                             "throughput bottleneck, the DEM half is not")
    args = parser.parse_args()
    apply_gdal_env()

    global _INDEX
    _INDEX = load_index(args.corpus)
    log(f"crop index: {len(_INDEX)} sidecars")
    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip())
    cap = MAX_WORKERS if "osm" in sources else 32   # only Overpass needs care
    workers = max(1, min(args.workers, cap))
    args.out.mkdir(parents=True, exist_ok=True)
    wanted = load_crop_ids(args.crops)
    todo = [(c, b) for c, b in wanted
            if (args.force or not (args.out / f"{c}.json").exists())
            and c in _INDEX]
    log(f"{len(wanted)} crops, {len(todo)} to build, {workers} workers")

    ledger = args.out / "failures.jsonl"
    done = 0
    started = time.time()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(build_one, c, _INDEX[c], args.out,
                               sources): c for c, _b in todo}
        for future in as_completed(futures):
            done += 1
            try:
                future.result()
            except Exception:
                with ledger.open("a") as handle:
                    handle.write(json.dumps({
                        "crop_id": futures[future],
                        "error": traceback.format_exc()}) + "\n")
                log(f"FAILED {futures[future]}")
                continue
            if done % 10 == 0 or done == len(todo):
                rate = done / max(time.time() - started, 1e-9) * 3600
                log(f"{done}/{len(todo)} ({rate:.0f}/h)")
    log(f"done in {(time.time() - started) / 60:.1f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
