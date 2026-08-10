#!/usr/bin/env python
"""Build S2IN-v1 stacks for the P-S2 pilot (plan V2.4 §4.1).

    python scripts/ps2_fetch.py --sample reports/ps2_pilot/seed_sample.json \
        --out /path/to/ps2 --workers 24

Resumable by re-running: a crop whose `.npz` and manifest already exist is
skipped, and a crop that failed is retried. Nothing here decides anything -
selection is `s2in_v1.select_frames`, reads are `s2in_io` - so this file is
only orchestration, a failure ledger and the on-disk shape.

One stack is 10 frames x 10 bands x 128 x 128 uint16 plus the raw SCL plane
per frame, about 2 MB compressed. At the pilot's 400 crops that is under a
gigabyte; at the 1M-crop target it is a storage decision in its own right,
flagged rather than assumed.

A crop that predates the S2 epoch, or whose reference date cannot be
resolved, is still *written*: an all-masked stack with its reason recorded.
Deleting it would hide the stratum that G-DEPLOY has to show abstaining.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from concurrent.futures import (ProcessPoolExecutor,
                                ThreadPoolExecutor, as_completed)
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.aerial.corpus.s2in_io import (  # noqa: E402
    DEFAULT_PROVIDER, FALLBACK_PROVIDER, S2_GRID_PX, THIN_ARCHIVE_SCENES,
    apply_gdal_env, crop_window, describe_exception, frame_is_complete,
    lonlat_bbox, make_probe, read_frame_bands, search_scenes_with_fallback,
    search_window_for,
)
from data.aerial.corpus.s2in_v1 import (  # noqa: E402
    ANCHOR_MAX_LAG_DAYS, BANDS, DEFAULT_CLOUD_THRESHOLD, MISSING_PRE_S2_EPOCH,
    N_FRAMES, NEAR_DATE_MAX_LAG_DAYS, S2_EPOCH_START, resolve_reference_date,
    select_frames,
)

# the archive window candidates are drawn from: the burst reaches +-365 days
# and the anchors reach into the reference year, so a year either side plus
# the anchor slack covers every rule without a second search
SEARCH_BACK_DAYS = 365 + ANCHOR_MAX_LAG_DAYS
SEARCH_FORWARD_DAYS = 365 + ANCHOR_MAX_LAG_DAYS

_print_lock = threading.Lock()


def log(message: str) -> None:
    with _print_lock:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def stack_paths(out: Path, crop: dict) -> tuple[Path, Path]:
    folder = out / "stacks" / crop["block"]
    return (folder / f"{crop['crop_id']}.npz",
            folder / f"{crop['crop_id']}.manifest.json")


def empty_stack(reason: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return (np.zeros((N_FRAMES, len(BANDS), S2_GRID_PX, S2_GRID_PX),
                     dtype=np.uint16),
            np.zeros((N_FRAMES, S2_GRID_PX, S2_GRID_PX), dtype=np.uint8),
            np.zeros(N_FRAMES, dtype=bool))


def build_one(crop: dict, out: Path, *, cloud_threshold: float,
              band_workers: int, provider: str = DEFAULT_PROVIDER,
              fallback: str | None = FALLBACK_PROVIDER) -> dict:
    """Worker entry point. Every exception is turned into a plain description
    here, inside the worker, because an exception that escapes a process pool
    must be picklable and `urllib`'s is not - a raised `HTTPError` replaced its
    own 400 with `cannot pickle '_io.BufferedReader'` on the way home."""
    apply_gdal_env()
    try:
        return _build_one(crop, out, cloud_threshold=cloud_threshold,
                          band_workers=band_workers, provider=provider,
                          fallback=fallback)
    except Exception as error:                       # noqa: BLE001
        return {"crop_id": crop.get("crop_id"), "block": crop.get("block"),
                "status": "error", "n_valid": 0,
                "error": describe_exception(error)}


def _build_one(crop: dict, out: Path, *, cloud_threshold: float,
               band_workers: int, provider: str = DEFAULT_PROVIDER,
               fallback: str | None = FALLBACK_PROVIDER) -> dict:
    npz_path, manifest_path = stack_paths(out, crop)
    npz_path.parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    window = crop_window(crop)
    reference = None
    reason = None
    try:
        reference = resolve_reference_date(
            {"acquired_start": crop.get("acquired_start"),
             "acquired_end": crop.get("acquired_end"),
             "acquired_precision": crop.get("acquired_precision")})
    except ValueError:
        reason = "unresolvable_reference_date"

    if reference is not None and reference.window[1] < S2_EPOCH_START:
        reason = MISSING_PRE_S2_EPOCH

    window_dates = None
    if reason is None:
        window_dates = search_window_for(reference.date,
                                         back_days=SEARCH_BACK_DAYS,
                                         forward_days=SEARCH_FORWARD_DAYS)
        if window_dates is None:
            # the reference midpoint sits before the archive begins by more
            # than the near-date reach: there is nothing admissible to search
            reason = "reference_predates_s2_epoch"

    if reason is not None:
        bands, scl, valid = empty_stack(reason)
        manifest = {"crop_id": crop["crop_id"], "block": crop["block"],
                    "status": "masked", "missing_reason": reason,
                    "n_valid": 0, "frames": [],
                    "target_reference_date": None,
                    "seconds": round(time.time() - started, 2)}
    else:
        start, end = window_dates
        scenes, used_provider = search_scenes_with_fallback(
            lonlat_bbox(crop), start, end, primary=provider,
            fallback=fallback)
        probe = make_probe(window, provider=used_provider)
        stack = select_frames(scenes, reference.date, probe,
                              cloud_threshold=cloud_threshold)
        by_id = {s.scene_id: s for s in scenes}

        bands, scl, valid = empty_stack("")
        read_failures: dict[str, list] = {}

        def read_slot(index: int):
            frame = stack.frames[index]
            if not frame.valid:
                return index, None, None, []
            assets = by_id[frame.scene_id].assets
            cube, plane, failures = read_frame_bands(assets, window,
                                                    provider=used_provider)
            return index, cube, plane, failures

        with ThreadPoolExecutor(max_workers=band_workers) as pool:
            for index, cube, plane, failures in pool.map(
                    read_slot, range(len(stack.frames))):
                if cube is None:
                    continue
                if not frame_is_complete(failures):
                    # a partly-read frame is masked, not carried: zeros in a
                    # band are not a measurement (s2in_io.frame_is_complete)
                    read_failures[str(index)] = failures + ["frame_masked"]
                    continue
                bands[index] = cube
                scl[index] = plane
                valid[index] = True

        manifest = {
            "crop_id": crop["crop_id"], "block": crop["block"],
            "status": "built",
            "n_valid": int(valid.sum()),
            "n_candidate_scenes": len(scenes),
            "provider": used_provider,
            "frames": [f.as_dict() for f in stack.frames],
            "read_failures": read_failures,
            "search_window": [start.isoformat(), end.isoformat()],
            "seconds": round(time.time() - started, 2),
            **stack.manifest,
            **reference.as_dict(),
        }

    manifest.update(
        window={"crs": window.crs, "width": window.width,
                "height": window.height,
                "transform": list(window.transform)[:6]},
        bands=list(BANDS),
        draw_reason=crop.get("draw_reason"), gold=crop.get("gold"),
    )
    np.savez_compressed(npz_path, bands=bands, scl=scl, frame_valid=valid)
    manifest_path.write_text(json.dumps(manifest, indent=1, default=str))
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--band-workers", type=int, default=6)
    parser.add_argument("--cloud-threshold", type=float,
                        default=DEFAULT_CLOUD_THRESHOLD)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--fallback-provider", default=FALLBACK_PROVIDER)
    parser.add_argument("--rebuild-thin", type=int, default=0,
                        help="rebuild stacks with fewer than this many valid "
                             "frames (archive-thinness repair)")
    args = parser.parse_args()

    apply_gdal_env()
    sample = json.loads(args.sample.read_text())
    crops = sample["crops"][:args.limit] if args.limit else sample["crops"]
    args.out.mkdir(parents=True, exist_ok=True)

    todo = []
    for crop in crops:
        npz_path, manifest_path = stack_paths(args.out, crop)
        if not args.force and npz_path.exists() and manifest_path.exists():
            if not args.rebuild_thin:
                continue
            try:
                built = json.loads(manifest_path.read_text())
            except (OSError, ValueError):
                built = {}
            thin = (built.get("status") == "built"
                    and built.get("n_valid", 0) < args.rebuild_thin)
            if not thin:
                continue
        todo.append(crop)
    log(f"{len(crops)} crops in sample, {len(todo)} to build, "
        f"{args.workers} workers x {args.band_workers} band threads")

    ledger_path = args.out / "failures.jsonl"
    done = 0
    started = time.time()
    # PROCESSES, not threads. GDAL's /vsicurl layer wedges under sustained
    # many-threaded use in one interpreter: the run goes quiet with no
    # exception, no CPU and no further writes - observed three times, at 20,
    # 12 and 6 threads. One crop per process isolates that state, and a
    # wedged crop costs one process rather than the run.
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(build_one, crop, args.out,
                               cloud_threshold=args.cloud_threshold,
                               band_workers=args.band_workers,
                               provider=args.provider,
                               fallback=args.fallback_provider): crop
                   for crop in todo}
        for future in as_completed(futures):
            crop = futures[future]
            done += 1
            try:
                manifest = future.result()
            except Exception:
                manifest = {"crop_id": crop["crop_id"], "status": "error",
                            "n_valid": 0, "error": traceback.format_exc()}
            if manifest.get("status") == "error":
                with ledger_path.open("a") as handle:
                    handle.write(json.dumps({
                        "crop_id": crop["crop_id"],
                        "error": manifest["error"]}) + "\n")
                log(f"FAILED {crop['crop_id']}: {manifest['error'][:160]}")
                continue
            if done % 10 == 0 or done == len(todo):
                rate = done / max(time.time() - started, 1e-9)
                log(f"{done}/{len(todo)} built "
                    f"({rate * 3600:.0f}/h, last n_valid="
                    f"{manifest['n_valid']})")
    log(f"done in {(time.time() - started) / 60:.1f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
