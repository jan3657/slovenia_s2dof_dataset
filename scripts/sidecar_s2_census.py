"""Phase 0 S2 census: STAC-search a stratified 500-crop sample and predict
ok/degraded/rejected rates per source at two cloud thresholds (optimistic
20%, conservative 5%). Also harvests real asset hrefs for the soak test.

    python scripts/sidecar_s2_census.py --n 500

--source/--cap run a supplementary, single-source deep-dive instead (all of
that source's crops, capped, seed 0): writes <source>_deep.json alongside
the main artifacts and never touches them.

    python scripts/sidecar_s2_census.py --source nz_linz --cap 60
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.sidecars.contract import (SIDECAR_ROOT, load_crops, to_dualstack,
                                    wgs84_bbox)
from data.sidecars.s2_census_core import (ARCHIVE_START, predict_status,
                                          search_window, stratified_sample)

STAC = "https://earth-search.aws.element84.com/v1"
OUT = SIDECAR_ROOT / "s2_census"


def _search(client, row, ref: datetime.date):
    start, end = search_window(ref)
    return list(client.search(
        collections=["sentinel-2-l2a"], bbox=wgs84_bbox(row),
        datetime=f"{start}/{end}", max_items=400).items())


def census_one(row) -> dict:
    from pystac_client import Client
    client = Client.open(STAC, timeout=60)
    ref: datetime.date = row.ref_date
    items = _search(client, row, ref)
    # Pre-archive HR dates (before global S2 L2A coverage) are expected to
    # return zero candidates at their true ref_date -- that's archive
    # physics, not a coverage gap. Re-anchor at ARCHIVE_START and flag it.
    ref_clamped = False
    if not items and ref < ARCHIVE_START:
        ref = ARCHIVE_START
        items = _search(client, row, ref)
        ref_clamped = True
    recs = [{"datetime": i.properties["datetime"],
             "cloud": float(i.properties.get("eo:cloud_cover", 100.0))}
            for i in items]
    hrefs = [to_dualstack(i.assets["red"].href) for i in items[:3]]
    out = {"crop_id": row.crop_id, "source_id": row.source_id,
           "precision": row.acquired_precision, "hrefs": hrefs,
           "ref_is_fallback": bool(row.ref_date_is_fallback),
           "ref_clamped": ref_clamped}
    for tag, thr in (("opt", 20.0), ("cons", 5.0)):
        p = predict_status(recs, ref, row.hemisphere, cloud_max=thr)
        out.update({f"{k}_{tag}": v for k, v in p.items()})
    return out


def _run_census(sample: pd.DataFrame, workers: int) -> tuple[pd.DataFrame, list]:
    rows, errors = [], []
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(census_one, r): r.crop_id
                for r in sample.itertuples()}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                rows.append(f.result())
            except Exception as e:            # record, never wedge the census
                errors.append({"crop_id": futs[f], "error": repr(e)})
            if i % 50 == 0:
                print(f"{i}/{len(sample)} done, {len(errors)} errors")
    return pd.DataFrame(rows), errors


def run_deep_dive(source: str, cap: int, workers: int) -> None:
    """All of one source's crops (capped, seed 0) — never touches the main
    500-crop artifacts; written to <source>_deep.json instead."""
    crops = load_crops()
    sub = crops[crops.source_id == source]
    sample = (sub.sample(min(cap, len(sub)), random_state=0)
                 .sort_values("crop_id").reset_index(drop=True))
    df, errors = _run_census(sample, workers)
    OUT.mkdir(parents=True, exist_ok=True)
    failing = df[df.status_opt != "ok"][
        ["crop_id", "ref_clamped", "status_opt", "n_candidates_opt",
         "n_clear_opt", "status_cons", "n_candidates_cons", "n_clear_cons"]
    ].to_dict("records")
    deep = {
        "source_id": source, "n_pool": len(sub), "n_sampled": len(sample),
        "n_errors": len(errors), "errors": errors[:20],
        "status_counts_opt": df.status_opt.value_counts().to_dict(),
        "status_counts_cons": df.status_cons.value_counts().to_dict(),
        "ok_rate_opt": float((df.status_opt == "ok").mean()) if len(df) else None,
        "ok_rate_cons": float((df.status_cons == "ok").mean()) if len(df) else None,
        "n_clamped": int(df.ref_clamped.sum()) if len(df) else 0,
        "failing_crops": failing,
    }
    (OUT / f"{source}_deep.json").write_text(json.dumps(deep, indent=2))
    print(json.dumps({k: deep[k] for k in
                      ("n_pool", "n_sampled", "n_errors",
                       "ok_rate_opt", "ok_rate_cons")}))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--source", type=str, default=None,
                    help="Deep-dive one source instead of the stratified "
                         "500-crop census; writes <source>_deep.json.")
    ap.add_argument("--cap", type=int, default=60,
                    help="Max crops for --source deep-dive (seed 0).")
    args = ap.parse_args()

    if args.source:
        run_deep_dive(args.source, args.cap, args.workers)
        return

    sample = stratified_sample(load_crops(), n=args.n)
    df, errors = _run_census(sample, args.workers)
    OUT.mkdir(parents=True, exist_ok=True)
    df.drop(columns=["hrefs"]).to_parquet(OUT / "s2_census.parquet")
    urls = sorted({h for hs in df.hrefs for h in hs})
    (OUT / "soak_urls.json").write_text(json.dumps(urls, indent=2))
    summary = {
        "n_sampled": len(sample), "n_ok_queries": len(df),
        "n_errors": len(errors), "errors": errors[:20],
        "by_source_opt": df.groupby("source_id").status_opt
                           .value_counts(normalize=True).unstack()
                           .fillna(0).round(3).to_dict(),
        "by_source_cons": df.groupby("source_id").status_cons
                            .value_counts(normalize=True).unstack()
                            .fillna(0).round(3).to_dict(),
        "overall_ok_opt": float((df.status_opt == "ok").mean()),
        "overall_ok_cons": float((df.status_cons == "ok").mean()),
        "fallback_share": float(df.ref_is_fallback.mean()),
        "n_clamped": int(df.ref_clamped.sum()),
    }
    (OUT / "s2_census_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: summary[k] for k in
                      ("overall_ok_opt", "overall_ok_cons", "n_errors",
                       "fallback_share", "n_clamped")}))


if __name__ == "__main__":
    main()
