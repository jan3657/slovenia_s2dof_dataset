#!/usr/bin/env python
"""Build qc_hr_assisted_v1/index.parquet (spec §5.7): HR-vs-S2
registration scores for every crop, evaluation-only.

Local reads only (HR PNGs + stored s2stack NPZs, no network). Every
sd35_v1 crop gets an explicit row in the shared sidecar vocabulary
(spec §1): `usable`, or `missing` with a reason (rejected stack / no
valid burst frame). The output directory is the §14
firewall boundary — deployment-equivalent loaders never join this file.

    python scripts/qc_hr_build.py --workers 32
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.sidecars.contract import EXPORT_ROOT, SIDECAR_ROOT, load_crops  # noqa: E402
from data.sidecars.qc_registration import hr_grey_10m, phase_correlate  # noqa: E402

STACK_ROOT = SIDECAR_ROOT / "s2stack_v1"
OUT_ROOT = SIDECAR_ROOT / "qc_hr_assisted_v1"
VERSION = "qc_hr_assisted_v1.0"
CORE = 102          # px of the 1024 m footprint at 10 m


def best_burst_index(z) -> int | None:
    """The valid near-date frame closest to the reference date (tie:
    earliest acquisition) — the frame the HR target should resemble."""
    cands = [(abs(int(z["days_from_reference"][i])),
              str(z["acq_datetime"][i]), i)
             for i in range(len(z["frame_valid"]))
             if z["frame_valid"][i] and str(z["slot_type"][i]) == "near"]
    return min(cands)[2] if cands else None


def qc_one(crop: dict) -> dict:
    crop_id = crop["crop_id"]
    base = {"crop_id": crop_id, "version": VERSION,
            "evaluation_only": True}
    npz_path = STACK_ROOT / "npz" / f"{crop_id}.npz"
    if crop["stack_status"] == "rejected":
        return {**base, "status": "missing", "reason": "stack_rejected",
                "best_frame_index": None, "best_frame_datetime": "",
                "registration_score": None, "shift_east_m": None,
                "shift_north_m": None, "abs_shift_m": None}
    z = np.load(npz_path, allow_pickle=False)
    i = best_burst_index(z)
    if i is None:
        return {**base, "status": "missing", "reason": "no_valid_burst",
                "best_frame_index": None, "best_frame_datetime": "",
                "registration_score": None, "shift_east_m": None,
                "shift_north_m": None, "abs_shift_m": None}

    from pyproj import Transformer
    hr = hr_grey_10m(crop["png_path"])
    t = z["transform_10m"]
    left, top = float(t[2]), float(t[5])
    tr = Transformer.from_crs(crop["crs"], str(z["crs_10m"]), always_xy=True)
    cx, cy = tr.transform(crop["cx"], crop["cy"])
    # HR-footprint window inside the stack grid, plus the sub-pixel offset
    # the rounding leaves behind (subtracted from the measured shift).
    col_f = (cx - CORE / 2 * 10 - left) / 10.0
    row_f = (top - (cy + CORE / 2 * 10)) / 10.0
    col0, row0 = int(round(col_f)), int(round(row_f))
    exp_dx, exp_dy = col_f - col0, row_f - row0
    visible = (z["b10"][i, :3].astype(np.float32)
               + float(z["boa_add_offset"][i])).mean(axis=0)
    patch = visible[row0:row0 + CORE, col0:col0 + CORE]
    if patch.shape != (CORE, CORE):
        return {**base, "status": "missing", "reason": "window_out_of_stack",
                "best_frame_index": int(i),
                "best_frame_datetime": str(z["acq_datetime"][i]),
                "registration_score": None, "shift_east_m": None,
                "shift_north_m": None, "abs_shift_m": None}
    dy, dx, score = phase_correlate(hr, patch)
    east = (dx - exp_dx) * 10.0
    north = -(dy - exp_dy) * 10.0
    return {**base, "status": "usable", "reason": "",
            "best_frame_index": int(i),
            "best_frame_datetime": str(z["acq_datetime"][i]),
            "registration_score": round(score, 4),
            "shift_east_m": round(east, 2),
            "shift_north_m": round(north, 2),
            "abs_shift_m": round(float(np.hypot(east, north)), 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    crops = load_crops().sort_values("crop_id").reset_index(drop=True)
    stack_index = pd.read_parquet(STACK_ROOT / "index.parquet")[
        ["crop_id", "status"]].rename(columns={"status": "stack_status"})
    crops = crops.merge(stack_index, on="crop_id", validate="1:1")
    if args.limit:
        crops = crops.iloc[:args.limit]

    payloads = [{"crop_id": r.crop_id, "crs": r.crs,
                 "png_path": str(EXPORT_ROOT / r.png_path),
                 "cx": (r.bbox_west + r.bbox_east) / 2,
                 "cy": (r.bbox_south + r.bbox_north) / 2,
                 "stack_status": r.stack_status}
                for r in crops.itertuples()]

    rows, failures = [], []
    started = time.time()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(qc_one, p): p["crop_id"] for p in payloads}
        for n, fut in enumerate(as_completed(futs), 1):
            try:
                rows.append(fut.result())
            except Exception:
                failures.append({"crop_id": futs[fut],
                                 "error": traceback.format_exc()})
            if n % 2000 == 0:
                print(f"  {n}/{len(payloads)} "
                      f"({n / (time.time() - started) * 3600:.0f}/h)",
                      flush=True)
    if failures:
        OUT_ROOT.mkdir(parents=True, exist_ok=True)
        (OUT_ROOT / "failures.jsonl").write_text(
            "\n".join(json.dumps(f) for f in failures))
        print(f"{len(failures)} failures; not writing an index", flush=True)
        return 1

    index = pd.DataFrame(rows).sort_values("crop_id").reset_index(drop=True)
    assert len(index) == len(crops), "census: row count mismatch"
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    index.to_parquet(OUT_ROOT / "index.parquet", index=False)
    scored = index[index.status == "usable"]
    report = {
        "version": VERSION,
        "built_at": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat(timespec="seconds"),
        "n_crops": len(index),
        "n_usable": int((index.status == "usable").sum()),
        "n_missing": int((index.status == "missing").sum()),
        "missing_reasons": index[index.status == "missing"]
                           .reason.value_counts().to_dict(),
        "score_p50": round(float(scored.registration_score.median()), 4)
                     if len(scored) else None,
        "abs_shift_m_p50": round(float(scored.abs_shift_m.median()), 2)
                           if len(scored) else None,
        "abs_shift_m_p90": round(float(scored.abs_shift_m.quantile(0.9)), 2)
                           if len(scored) else None,
        "evaluation_only": True,
        "deploy_firewall": "spec §14: deployment-equivalent loaders must "
                           "never read this sidecar",
    }
    (OUT_ROOT / "build_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
