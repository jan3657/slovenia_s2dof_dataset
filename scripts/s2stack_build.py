#!/usr/bin/env python
"""Build s2stack_v1.0 payloads (spec §5): one NPZ per crop under
$VEGA_DATA/sidecars/s2stack_v1/npz/, one result JSON per crop under
results/. Resumable: crops with an existing result JSON (and payload,
where one is due) are skipped, so re-running a shard finishes it.

    python scripts/s2stack_build.py --shard 0 --n-shards 16 --workers 14
    python scripts/s2stack_build.py --crops ids.txt --workers 4   # subset

One crop per process (GDAL /vsicurl wedges under threads). Infra errors
write no result JSON (retried next run); data-driven rejections are
terminal results.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.sidecars import s2stack_fetch as fetch                  # noqa: E402
from data.sidecars.contract import SIDECAR_ROOT, load_crops, wgs84_bbox  # noqa: E402
from data.sidecars.s2stack_change import change_conf, change_suspect  # noqa: E402
from data.sidecars.s2stack_core import (ANCHOR_MAX_DOY_DIST, BANDS_10M,  # noqa: E402
                                        BANDS_20M, CLOUD_MAX, GRID10_PX,
                                        GRID20_PX, MIN_COVERAGE,
                                        SEARCH_HALF_WINDOW_DAYS, VERSION,
                                        boa_offset, cloud_stats,
                                        deterministic_savez, s2_window)
from data.sidecars.s2stack_select import select_frames            # noqa: E402

OUT_ROOT = SIDECAR_ROOT / "s2stack_v1"      # --out-root overrides (QC rebuilds)
ACCEPT_EMPTY_SEARCH = False
N_FRAMES = 10
CLOUDPROB_UNAVAILABLE = 255     # PC exposes no cloud-probability asset

MANIFEST_PARAMS = {
    "version": VERSION,
    "cloud_max": CLOUD_MAX,
    "min_coverage": MIN_COVERAGE,
    "scl_cloud_classes": [3, 8, 9, 10],
    "search_half_window_days": SEARCH_HALF_WINDOW_DAYS,
    "anchor_max_doy_dist": ANCHOR_MAX_DOY_DIST,
    "bands_10m": list(BANDS_10M),
    "bands_20m": list(BANDS_20M),
    "cloudprob_available": False,
    "resampling": "none; stored grids are pixel-aligned windows of the "
                  "granule's native 10 m / 20 m UTM lattices",
    "stac": fetch.STAC_URL,
    "collection": fetch.COLLECTION,
    "change_conf_formula": "255*(1-min(1,4*mean_b(|x-ref|/(x+ref+2000)))), "
                           "ref = median over valid burst frames, "
                           "DN harmonised by boa_add_offset",
    "change_suspect_rule": ">2% of central-footprint pixels with mean "
                           "burst disagreement (1-conf/255) above 0.5",
}


def _utm_epsg_from_lonlat(lon: float, lat: float) -> int:
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def _empty_arrays(t10, t20, epsg: int) -> dict:
    return {
        "b10": np.zeros((N_FRAMES, 4, GRID10_PX, GRID10_PX), np.uint16),
        "b20": np.zeros((N_FRAMES, 6, GRID20_PX, GRID20_PX), np.uint16),
        "scl": np.zeros((N_FRAMES, GRID20_PX, GRID20_PX), np.uint8),
        "cloudprob": np.full((N_FRAMES, GRID20_PX, GRID20_PX),
                             CLOUDPROB_UNAVAILABLE, np.uint8),
        "coverage_10m": np.zeros((N_FRAMES, GRID10_PX, GRID10_PX), np.uint8),
        "change_conf_cond": np.zeros((N_FRAMES, GRID10_PX, GRID10_PX),
                                     np.uint8),
        "frame_valid": np.zeros(N_FRAMES, bool),
        "days_from_reference": np.zeros(N_FRAMES, np.int32),
        "doy": np.full(N_FRAMES, -1, np.int16),
        "orbit": np.full(N_FRAMES, -1, np.int16),
        "boa_add_offset": np.zeros(N_FRAMES, np.int16),
        "cloud_frac": np.full(N_FRAMES, np.nan, np.float32),
        "coverage_frac": np.full(N_FRAMES, np.nan, np.float32),
        "scene_id": np.array([""] * N_FRAMES, dtype="U128"),
        "acq_datetime": np.array([""] * N_FRAMES, dtype="U32"),
        "tile_id": np.array([""] * N_FRAMES, dtype="U16"),
        "processing_baseline": np.array([""] * N_FRAMES, dtype="U8"),
        "slot_type": np.array([""] * N_FRAMES, dtype="U16"),
        "change_suspect": np.bool_(False),
        "crs_10m": np.array(f"EPSG:{epsg}"),
        "crs_20m": np.array(f"EPSG:{epsg}"),
        "transform_10m": np.array([t10.a, t10.b, t10.c,
                                   t10.d, t10.e, t10.f], np.float64),
        "transform_20m": np.array([t20.a, t20.b, t20.c,
                                   t20.d, t20.e, t20.f], np.float64),
    }


def _finish(crop_id: str, arrays: dict, manifest: dict, status: str,
            reason: str, frames_meta: list, started: float,
            extra: dict | None = None) -> dict:
    arrays["manifest"] = np.array(json.dumps(manifest, sort_keys=True))
    npz_path = OUT_ROOT / "npz" / f"{crop_id}.npz"
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = npz_path.with_suffix(".npz.tmp")
    deterministic_savez(tmp, **arrays)
    tmp.replace(npz_path)
    digest = hashlib.sha256(npz_path.read_bytes()).hexdigest()
    result = {
        "crop_id": crop_id, "status": status, "reason": reason,
        "version": VERSION,
        "n_valid_frames": int(arrays["frame_valid"].sum()),
        "n_burst_valid": int(sum(1 for f in frames_meta
                                 if f["frame_valid"] and f["slot_type"] == "near")),
        "n_anchor_valid": int(sum(1 for f in frames_meta
                                  if f["frame_valid"]
                                  and f["slot_type"] != "near")),
        "change_suspect": bool(arrays["change_suspect"]),
        "s2_crs": str(arrays["crs_10m"]),
        "payload_path": str(npz_path.relative_to(OUT_ROOT)),
        "payload_sha256": digest,
        "payload_bytes": npz_path.stat().st_size,
        "frames": frames_meta,
        "seconds": round(time.time() - started, 2),
    }
    result.update(extra or {})
    rpath = OUT_ROOT / "results" / f"{crop_id}.json"
    rpath.parent.mkdir(parents=True, exist_ok=True)
    rtmp = rpath.with_suffix(".json.tmp")
    rtmp.write_text(json.dumps(result))
    rtmp.replace(rpath)
    return result


def _masked_frame_meta(slot_type: str) -> dict:
    return {"slot_type": slot_type, "frame_valid": False, "scene_ids": [],
            "datetime": "", "orbit": None, "tile_ids": [], "doy": None,
            "days_from_reference": None, "processing_baseline": "",
            "boa_add_offset": 0, "cloud_frac": None, "coverage_frac": None}


class _FrameAssetError(RuntimeError):
    """A chosen frame's band assets are unreadable; carries the candidate
    key so the caller can exclude it and reselect."""

    def __init__(self, key):
        super().__init__(f"unreadable assets for candidate {key}")
        self.key = key


def _read_frames(slots, t10, t20, epsg: int, ref_date, scl_cache: dict
                 ) -> tuple[dict, list]:
    """Fill the payload arrays for the selected slots."""
    arrays = _empty_arrays(t10, t20, epsg)
    frames_meta = []
    for i, slot in enumerate(slots):
        arrays["slot_type"][i] = slot.slot_type
        if not slot.frame_valid:
            frames_meta.append(_masked_frame_meta(slot.slot_type))
            continue
        c = slot.candidate
        try:
            for b, band in enumerate(BANDS_10M):
                arrays["b10"][i, b] = fetch.mosaic_window(
                    c["items"], band, t10, GRID10_PX, GRID10_PX)
            for b, band in enumerate(BANDS_20M):
                arrays["b20"][i, b] = fetch.mosaic_window(
                    c["items"], band, t20, GRID20_PX, GRID20_PX)
        except Exception as error:           # noqa: BLE001 — already retried
            raise _FrameAssetError(c["key"]) from error
        arrays["scl"][i] = scl_cache[c["key"]]
        arrays["coverage_10m"][i] = (arrays["b10"][i].max(axis=0) > 0
                                     ).astype(np.uint8)
        offset = boa_offset(c["baseline"])
        date = c["date"]
        arrays["frame_valid"][i] = True
        arrays["days_from_reference"][i] = (date - ref_date).days
        arrays["doy"][i] = date.timetuple().tm_yday
        arrays["orbit"][i] = c["orbit"]
        arrays["boa_add_offset"][i] = offset
        arrays["cloud_frac"][i] = slot.cloud_frac
        arrays["coverage_frac"][i] = slot.coverage
        arrays["scene_id"][i] = c["items"][0].id
        arrays["acq_datetime"][i] = c["datetime"]
        arrays["tile_id"][i] = c["tile_ids"][0]
        arrays["processing_baseline"][i] = c["baseline"]
        frames_meta.append({
            "slot_type": slot.slot_type, "frame_valid": True,
            "scene_ids": [it.id for it in c["items"]],
            "datetime": c["datetime"], "orbit": c["orbit"],
            "tile_ids": c["tile_ids"], "doy": int(arrays["doy"][i]),
            "days_from_reference": int(arrays["days_from_reference"][i]),
            "processing_baseline": c["baseline"], "boa_add_offset": offset,
            "cloud_frac": round(float(slot.cloud_frac), 4),
            "coverage_frac": round(float(slot.coverage), 4)})
    return arrays, frames_meta


def build_crop(crop: dict) -> dict:
    """Worker entry point, one crop per process."""
    fetch.apply_gdal_env()
    started = time.time()
    crop_id = crop["crop_id"]
    ref_date = datetime.date.fromisoformat(crop["ref_date"])
    manifest = dict(
        MANIFEST_PARAMS,
        crop_id=crop_id,
        target_reference_date=crop["ref_date"],
        target_reference_date_source=crop["ref_date_source"],
        target_reference_date_precision=crop["ref_date_precision"],
    )

    if crop["pre_s2_epoch"]:
        # §5.5: retain an all-masked stack; reject with pre_s2_epoch;
        # the reference date is never shifted to the archive start.
        epsg = _utm_epsg_from_lonlat(crop["lon"], crop["lat"])
        t10, t20 = s2_window(crop["bbox"], crop["crs"], f"EPSG:{epsg}")
        arrays = _empty_arrays(t10, t20, epsg)
        arrays["slot_type"] = np.array(
            ["near"] * 6 + ["anchor_jan", "anchor_apr",
                            "anchor_jul", "anchor_oct"], dtype="U16")
        frames = ([_masked_frame_meta("near") for _ in range(6)]
                  + [_masked_frame_meta(a) for a in
                     ("anchor_jan", "anchor_apr", "anchor_jul", "anchor_oct")])
        return _finish(crop_id, arrays, manifest, "rejected", "pre_s2_epoch",
                       frames, started)

    row = SimpleNamespace(crs=crop["crs"], bbox_west=crop["bbox"][0],
                          bbox_south=crop["bbox"][1],
                          bbox_east=crop["bbox"][2],
                          bbox_north=crop["bbox"][3])
    bbox84 = wgs84_bbox(row)
    items = fetch.search_items(bbox84, ref_date)
    candidates, epsg, n_dropped_crs = fetch.group_candidates(items, bbox84)
    manifest["n_candidates"] = len(candidates)
    manifest["n_dropped_minority_crs"] = n_dropped_crs

    if not candidates and not crop.get("accept_empty_search"):
        # Post-epoch land with zero scenes is almost certainly a transient
        # API empty, not archive truth: fail the crop (no result JSON) so
        # the next run retries; a mop-up pass with --accept-empty-search
        # converts persistent empties into terminal rejections.
        raise RuntimeError(f"empty STAC search for {crop_id} "
                           f"(ref {ref_date}) after retries")

    if not candidates:
        epsg = _utm_epsg_from_lonlat(crop["lon"], crop["lat"])
        t10, t20 = s2_window(crop["bbox"], crop["crs"], f"EPSG:{epsg}")
        arrays = _empty_arrays(t10, t20, epsg)
        arrays["slot_type"] = np.array(
            ["near"] * 6 + ["anchor_jan", "anchor_apr",
                            "anchor_jul", "anchor_oct"], dtype="U16")
        frames = ([_masked_frame_meta("near") for _ in range(6)]
                  + [_masked_frame_meta(a) for a in
                     ("anchor_jan", "anchor_apr", "anchor_jul", "anchor_oct")])
        return _finish(crop_id, arrays, manifest, "rejected", "no_candidates",
                       frames, started)

    t10, t20 = s2_window(crop["bbox"], crop["crs"], f"EPSG:{epsg}")
    scl_cache: dict = {}
    probe_failed: set = set()

    def probe(candidate: dict) -> tuple[float, float]:
        try:
            scl = fetch.mosaic_window(candidate["items"], "SCL", t20,
                                      GRID20_PX, GRID20_PX, np.uint8)
        except Exception:                    # noqa: BLE001 — already retried
            probe_failed.add(candidate["key"])
            return 1.0, 0.0                  # unreadable ⇒ inadmissible
        scl_cache[candidate["key"]] = scl
        return cloud_stats(scl)

    # A candidate whose SCL read but whose band COGs 404 (PC occasionally
    # holds items with missing assets) is excluded and selection reruns —
    # a dead scene must cost a slot pick, not the whole crop.
    excluded: set = set()
    for _ in range(4):
        usable = [c for c in candidates if c["key"] not in excluded]
        slots = select_frames(usable, ref_date, probe)
        try:
            arrays, frames_meta = _read_frames(slots, t10, t20, epsg,
                                               ref_date, scl_cache)
            break
        except _FrameAssetError as err:
            excluded.add(err.key)
    else:
        raise RuntimeError(f"asset reads kept failing for {crop_id} after "
                           f"excluding {sorted(excluded)}")
    # Only recorded when nonzero: the bulk of the corpus was built before
    # these counters existed, and a zero-valued key would break §15
    # checksum reproduction for every clean payload.
    if probe_failed:
        manifest["n_probe_failed"] = len(probe_failed)
    if excluded:
        manifest["n_excluded_dead_assets"] = len(excluded)

    burst = np.array([s.slot_type == "near" for s in slots])
    arrays["change_conf_cond"] = change_conf(
        arrays["b10"], arrays["frame_valid"], burst, arrays["boa_add_offset"])
    arrays["change_suspect"] = np.bool_(change_suspect(
        arrays["change_conf_cond"], arrays["frame_valid"] & burst))

    n_valid = int(arrays["frame_valid"].sum())
    status = ("ok" if n_valid >= 6 else
              "degraded" if n_valid >= 4 else "rejected")
    reason = ("" if status == "ok" else
              "partial_stack" if status == "degraded" else
              "insufficient_valid_frames")
    tiles = [f["tile_ids"][0] for f in frames_meta if f["frame_valid"]]
    extra = {"mgrs_tile": max(set(tiles), key=tiles.count) if tiles else "",
             "median_abs_days_from_reference": float(np.median(
                 [abs(f["days_from_reference"]) for f in frames_meta
                  if f["frame_valid"] and f["slot_type"] == "near"]))
             if any(f["frame_valid"] and f["slot_type"] == "near"
                    for f in frames_meta) else None}
    return _finish(crop_id, arrays, manifest, status, reason, frames_meta,
                   started, extra)


def crop_payload(row) -> dict:
    """The picklable per-crop dict handed to workers."""
    return {"crop_id": row.crop_id, "crs": row.crs,
            "bbox": [row.bbox_west, row.bbox_south,
                     row.bbox_east, row.bbox_north],
            "lon": float(row.lon), "lat": float(row.lat),
            "ref_date": row.ref_date.isoformat(),
            "ref_date_source": row.ref_date_source,
            "ref_date_precision": row.ref_date_precision,
            "pre_s2_epoch": bool(row.pre_s2_epoch),
            "accept_empty_search": ACCEPT_EMPTY_SEARCH}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--n-shards", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--crops", type=Path, default=None,
                    help="file of crop_ids (one per line) instead of a shard")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--accept-empty-search", action="store_true",
                    help="mop-up only: record a persistent empty search as "
                         "a terminal no_candidates rejection")
    ap.add_argument("--out-root", type=Path, default=None,
                    help="build into a different root (determinism checks)")
    args = ap.parse_args()

    global ACCEPT_EMPTY_SEARCH, OUT_ROOT
    ACCEPT_EMPTY_SEARCH = args.accept_empty_search
    if args.out_root:
        OUT_ROOT = args.out_root
    fetch.apply_gdal_env()
    crops = load_crops().sort_values("crop_id").reset_index(drop=True)
    if args.crops:
        wanted = {l.strip() for l in args.crops.read_text().splitlines()
                  if l.strip()}
        crops = crops[crops.crop_id.isin(wanted)]
    else:
        crops = crops.iloc[args.shard::args.n_shards]

    results_dir = OUT_ROOT / "results"
    npz_dir = OUT_ROOT / "npz"
    todo = []
    for row in crops.itertuples():
        if not args.force and (results_dir / f"{row.crop_id}.json").exists() \
                and (npz_dir / f"{row.crop_id}.npz").exists():
            continue
        todo.append(crop_payload(row))
    print(f"[shard {args.shard}/{args.n_shards}] {len(crops)} crops, "
          f"{len(todo)} to build, {args.workers} workers", flush=True)

    failures = OUT_ROOT / f"failures_shard{args.shard}.jsonl"
    done = errors = 0
    started = time.time()
    counts: dict[str, int] = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(build_crop, c): c["crop_id"] for c in todo}
        for fut in as_completed(futs):
            done += 1
            try:
                res = fut.result()
                counts[res["status"]] = counts.get(res["status"], 0) + 1
            except Exception:
                errors += 1
                with failures.open("a") as fh:
                    fh.write(json.dumps({"crop_id": futs[fut],
                                         "error": traceback.format_exc()})
                             + "\n")
            if done % 25 == 0 or done == len(todo):
                rate = done / max(time.time() - started, 1e-9) * 3600
                print(f"  {done}/{len(todo)} ({rate:.0f}/h) {counts} "
                      f"errors={errors}", flush=True)
    print(f"[shard {args.shard}] finished in "
          f"{(time.time() - started) / 60:.1f} min: {counts}, "
          f"errors={errors}", flush=True)
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
