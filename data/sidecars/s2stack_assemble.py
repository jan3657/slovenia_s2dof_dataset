"""Assemble the s2stack_v1 index.parquet and build_report.json from the
per-crop result JSONs, with the §15 census: every metadata crop_id gets
exactly one row with an explicit status, or assembly fails naming the
difference.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pandas as pd

from data.sidecars.s2stack_core import (CLOUD_MAX, MIN_COVERAGE,
                                        SEARCH_HALF_WINDOW_DAYS, VERSION)

OK_RATE_FLOOR = 0.80      # §15: below this the dataset build has failed
OK_RATE_TARGET = 0.90

INDEX_COLUMNS = [
    "crop_id", "status", "reason", "valid_frame_count", "n_burst_valid",
    "n_anchor_valid", "change_suspect", "median_abs_days_from_reference",
    "ref_date", "ref_date_source", "ref_date_precision", "s2_crs",
    "mgrs_tile", "payload_path", "payload_sha256", "payload_bytes",
    "version",
]


class CensusError(RuntimeError):
    pass


def assemble(build_root: Path, crops: pd.DataFrame
             ) -> tuple[pd.DataFrame, dict]:
    """(index, report) from build_root/results/*.json joined against the
    export's crop table (crop_id, source_id, ref_date columns)."""
    from concurrent.futures import ThreadPoolExecutor

    paths = sorted((Path(build_root) / "results").glob("*.json"))
    results = {}
    with ThreadPoolExecutor(32) as pool:   # ceph metadata latency dominates
        for rec in pool.map(lambda p: json.loads(p.read_text()), paths,
                            chunksize=64):
            results[rec["crop_id"]] = rec

    wanted = list(crops.crop_id)
    missing = sorted(set(wanted) - set(results))
    unknown = sorted(set(results) - set(wanted))
    if missing or unknown:
        raise CensusError(
            f"census failed: {len(missing)} crops without a result "
            f"(first: {missing[:5]}), {len(unknown)} results without a "
            f"crop (first: {unknown[:5]})")

    ref_cols = crops.set_index("crop_id")[
        ["source_id", "ref_date", "ref_date_source", "ref_date_precision"]]
    rows = []
    for crop_id in wanted:
        r = results[crop_id]
        meta = ref_cols.loc[crop_id]
        rows.append({
            "crop_id": crop_id,
            "status": r["status"],
            "reason": r["reason"],
            "valid_frame_count": r["n_valid_frames"],
            "n_burst_valid": r["n_burst_valid"],
            "n_anchor_valid": r["n_anchor_valid"],
            "change_suspect": bool(r["change_suspect"]),
            "median_abs_days_from_reference":
                r.get("median_abs_days_from_reference"),
            "ref_date": str(meta.ref_date),
            "ref_date_source": meta.ref_date_source,
            "ref_date_precision": meta.ref_date_precision,
            "s2_crs": r["s2_crs"],
            "mgrs_tile": r.get("mgrs_tile", ""),
            "payload_path": r["payload_path"],
            "payload_sha256": r["payload_sha256"],
            "payload_bytes": r["payload_bytes"],
            "version": r["version"],
            "source_id": meta.source_id,
            "seconds": r.get("seconds"),
        })
    index = pd.DataFrame(rows)

    counts = index.status.value_counts().to_dict()
    ok_rate = counts.get("ok", 0) / len(index)
    reasons = (index[index.reason != ""].reason.value_counts().to_dict())
    by_source = (index.groupby("source_id").status
                 .value_counts(normalize=True).unstack().fillna(0)
                 .round(4).to_dict())
    seconds = index.seconds.dropna()
    report = {
        "version": VERSION,
        "built_at": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat(timespec="seconds"),
        "n_crops": len(index),
        "status_counts": counts,
        "ok_rate": round(ok_rate, 4),
        "ok_rate_floor": OK_RATE_FLOOR,
        "ok_rate_target": OK_RATE_TARGET,
        "build_passed": ok_rate >= OK_RATE_FLOOR,
        "meets_target": ok_rate >= OK_RATE_TARGET,
        "reasons": reasons,
        "by_source_ok_rate": {s: round(float(v.get("ok", 0.0)), 4)
                              for s, v in pd.DataFrame(by_source).iterrows()}
                             if len(index) else {},
        "change_suspect_rate": round(float(index.change_suspect.mean()), 4),
        "total_payload_bytes": int(index.payload_bytes.sum()),
        "build_params": {
            "cloud_max": CLOUD_MAX, "min_coverage": MIN_COVERAGE,
            "search_half_window_days": SEARCH_HALF_WINDOW_DAYS},
        "seconds_per_crop_p50": round(float(seconds.median()), 2)
                                if len(seconds) else None,
        "seconds_per_crop_p90": round(float(seconds.quantile(0.9)), 2)
                                if len(seconds) else None,
    }
    return index.drop(columns=["seconds"]), report
